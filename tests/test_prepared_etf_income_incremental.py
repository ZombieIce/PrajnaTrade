"""Immutable suffix-only synthetic income update, with no source discovery."""

from hashlib import sha256

import pytest
from test_prepared_etf_income import REVISION, SOURCE, captured, no_checkpoint
from test_prepared_etf_income import roots as roots
from test_v2_etf_sina_income import DAYS, SYMBOL, factors, page

from prajna_core.data import etf_prepared_income as prepared
from prajna_core.data.etf_income_store import IncomeScopeError

TAIL = ["2025-03-24", "2025-03-25", "2025-03-26", "2025-03-27", "2025-03-28"]
TAIL_START = "2025-03-22"


def tail_capture(symbol, first, last, *, kind):
    assert (first, last) == (TAIL_START, TAIL[-1])
    material = captured(symbol, first, last, kind=kind)
    material["from"], material["through"] = first, last
    report, notice = material["info"]["reports"][0], material["info"]["announcements"][0]
    report.update(start=first, end=last, amount_per_unit="0.1")
    notice.update(published_on=TAIL[0], record_date=TAIL[1], ex_date=TAIL[2],
                  pay_date=TAIL[-1], amount_per_unit="0.1")
    for row, raw in ((report, b"invented separate tail report"), (notice, b"invented separate tail notice")):
        key = sha256(raw).hexdigest()
        row["document_sha256"] = key
        material["documents"][key] = raw
    material["capture"] = {"history": page(symbol, ((TAIL[1], TAIL[-1], "0.1"),), "0.1"),
                           "hfq": factors(symbol, ((first, "1", "0"), (TAIL[2], "1", "0.1")))}
    return material


def read(roots, days, revision=REVISION):
    return prepared.resolve(roots, SOURCE, [SYMBOL], days, "synthetic", source_revision=revision,
                            checkpoint=no_checkpoint)


def publish(roots, days, collect, revision=REVISION):
    return prepared.prepare_assets(roots, SOURCE, [SYMBOL], days, "synthetic", collect, no_checkpoint,
                                   source_revision=revision)


def test_only_new_calendar_suffix_collected_old_receipt_and_versions_unchanged(roots):
    prefix = publish(roots, DAYS, captured)
    before = {p: p.read_bytes() for p in roots.data.rglob("snapshot.json")}
    calls = []

    def collect(symbol, first, last, *, kind):
        calls.append((first, last))
        return tail_capture(symbol, first, last, kind=kind)

    result = publish(roots, [*DAYS, *TAIL], collect)
    assert calls == [(TAIL_START, TAIL[-1])]
    assert result["complete"] and result["assets_prepared"] == 1
    assert result["version"] != prefix["version"]
    assert [(n["ex_date"], n["amount"]) for n in result["notices"]] == [(DAYS[2], "0.2"), (TAIL[2], "0.1")]
    assert all(p.read_bytes() == raw for p, raw in before.items())
    assert read(roots, DAYS)["evidence_id"] == prefix["evidence_id"]
    assert read(roots, [*DAYS, *TAIL])["evidence_id"] == result["evidence_id"]
    repeat = publish(roots, [*DAYS, *TAIL], collect)
    assert repeat["assets_prepared"] == 0 and repeat["assets_reused"] == 1
    assert repeat["evidence_id"] == result["evidence_id"] and len(calls) == 1
    assert len(result["coverage"][SYMBOL]["components"]) == 2
    assert read(roots, TAIL)["complete"]


def test_missing_suffix_never_converts_to_verified_zero(roots):
    prefix = publish(roots, DAYS, captured)
    calls = []

    def unavailable(symbol, first, last, *, kind):
        calls.append((first, last))
        raise OSError("invented source unavailable")

    updated = publish(roots, [*DAYS, *TAIL], unavailable)
    assert not updated["complete"] and updated["coverage"][SYMBOL]["status"] == "incomplete"
    assert calls == [(TAIL_START, TAIL[-1])]
    assert read(roots, DAYS)["evidence_id"] == prefix["evidence_id"]
    assert not read(roots, [*DAYS, *TAIL])["complete"]
    assert publish(roots, [*DAYS, *TAIL], tail_capture)["complete"]


def test_late_tail_crossing_old_entitlement_refuses_join(roots):
    prefix = publish(roots, DAYS, captured)

    def crossing(symbol, first, last, *, kind):
        material = captured(symbol, first, last, kind=kind)
        material["from"], material["through"] = first, last
        row = material["info"]["announcements"][0]
        row.update(record_date=DAYS[-1], ex_date=TAIL[0], pay_date=TAIL[-1])
        material["info"]["reports"][0].update(start=first, end=last)
        material["capture"] = {
            "history": page(symbol, ((DAYS[-1], TAIL[-1], "0.2"),)),
            "hfq": factors(symbol, ((DAYS[-1], "1", "0"), (TAIL[0], "1", "0.2"))),
        }
        return material

    with pytest.raises(IncomeScopeError, match="crosses"):
        publish(roots, [*DAYS, *TAIL], crossing)
    assert read(roots, DAYS)["evidence_id"] == prefix["evidence_id"]



def test_revision_requires_original_segments_and_withdrawal_stays_uncovered(roots):
    original = publish(roots, DAYS, captured)
    joined = publish(roots, [*DAYS, *TAIL], tail_capture)
    previous = {p: p.read_bytes() for p in roots.data.rglob("snapshot.json")}
    revision = "2" * 64

    def withdrawn(symbol, first, last, *, kind):
        material = captured(symbol, first, last, kind=kind)
        old = material["info"]["announcements"][0]
        raw = b"synthetic correction"
        key = sha256(raw).hexdigest()
        material["info"]["announcements"].append({**old, "stage": "withdrawal", "published_on": DAYS[2],
                                                  "corrects": old["document_sha256"], "document_sha256": key})
        return material

    with pytest.raises(IncomeScopeError, match="original coverage interval"):
        publish(roots, [*DAYS, *TAIL], withdrawn, revision)
    changed = publish(roots, DAYS, withdrawn, revision)
    assert changed["version"] != original["version"] and not changed["complete"]
    assert changed["coverage"][SYMBOL]["reasons"] == ["withdrawal_requires_reconciliation"]
    assert not changed["notices"]
    assert all(p.read_bytes() == raw for p, raw in previous.items())
    assert not read(roots, [*DAYS, *TAIL])["complete"]
    assert not read(roots, [*DAYS, *TAIL], revision)["complete"]
    assert read(roots, TAIL)["complete"]
    assert joined["complete"]  # Already sealed result is unchanged; no re-run.


@pytest.mark.parametrize("problem", ["full_window", "wide_report"])
def test_legacy_wide_tail_refuses_before_normalizing_old_window(roots, monkeypatch, problem):
    initial = publish(roots, DAYS, captured)
    before = {p: p.read_bytes() for p in roots.data.rglob("snapshot.json")}

    def broad(symbol, first, last, *, kind):
        material = tail_capture(symbol, first, last, kind=kind)
        if problem == "full_window":
            material["from"] = DAYS[0]
        else:
            material["info"]["reports"][0]["start"] = DAYS[0]
        return material

    def no_normalize(*args, **kwargs):
        pytest.fail("A wide source must not re-normalize the already-covered prefix")

    with monkeypatch.context() as patched:
        patched.setattr(prepared, "_normalize", no_normalize)
        with pytest.raises(IncomeScopeError, match="exact tail interval"):
            publish(roots, [*DAYS, *TAIL], broad)
    assert all(p.read_bytes() == raw for p, raw in before.items())
    assert read(roots, DAYS)["evidence_id"] == initial["evidence_id"]


def test_join_requires_every_component_provenance(roots):
    publish(roots, DAYS, captured)
    joined = publish(roots, [*DAYS, *TAIL], tail_capture)
    component = joined["coverage"][SYMBOL]["components"][1]
    provenance, = [p for p in roots.data.rglob("snapshot.json")
                   if p.parent.parent.name == component["provenance_id"]]
    provenance.unlink()
    with pytest.raises(IncomeScopeError, match="provenance"):
        read(roots, [*DAYS, *TAIL])
    assert read(roots, DAYS)["complete"]


def test_correction_published_across_seam_blocks_independent_tail(roots):
    prefix = publish(roots, DAYS, captured)

    def amended(symbol, first, last, *, kind):
        material = tail_capture(symbol, first, last, kind=kind)
        original = material["info"]["announcements"][0]
        original["published_on"] = DAYS[-1]
        raw = b"invented correction from prior publication"
        key = sha256(raw).hexdigest()
        material["documents"][key] = raw
        material["info"]["announcements"].append({
            **original, "published_on": TAIL[0], "stage": "correction",
            "corrects": original["document_sha256"], "document_sha256": key,
        })
        return material

    with pytest.raises(IncomeScopeError, match="correction chain crosses"):
        publish(roots, [*DAYS, *TAIL], amended)
    assert read(roots, DAYS)["evidence_id"] == prefix["evidence_id"]


def test_left_extension_cannot_collect_known_fragment(roots):
    prefix = publish(roots, DAYS, captured)

    def no_collect(*args, **kwargs):
        pytest.fail("A left expansion is not the approved contiguous suffix")

    with pytest.raises(IncomeScopeError, match="left expansion"):
        publish(roots, ["2025-03-14", *DAYS], no_collect)
    assert read(roots, DAYS)["evidence_id"] == prefix["evidence_id"]


def test_b0a1_shared_income_choice_does_not_enable_validation_evidence(monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    from prajna_core.data import etf_named_income, etf_research

    calls = []

    def explicit(*args, **kwargs):
        calls.append("explicit")
        return "explicit"

    def named(*args, **kwargs):
        calls.append("named")
        return "named"

    monkeypatch.setattr(etf_research, "resolve_income", explicit)
    monkeypatch.setattr(etf_named_income, "resolve_named", named)
    args = SimpleNamespace(dataset="fixed", dividends="research", income_version=None)
    assert etf_research._portfolio_income(None, args, [SYMBOL], DAYS, "synthetic", view=object()) == "named"
    args.income_version = "x"
    assert etf_research._portfolio_income(None, args, [SYMBOL], DAYS, "synthetic", view=object()) == "explicit"
    args.dividends, args.income_version = "reviewed", None
    assert etf_research._portfolio_income(None, args, [SYMBOL], DAYS, "synthetic", view=object()) == "explicit"
    args.dividends, args.dataset = "research", None
    assert etf_research._portfolio_income(None, args, [SYMBOL], DAYS, "synthetic") == "explicit"
    assert calls == ["named", "explicit", "explicit", "explicit"]

    def forbidden(*args, **kwargs):
        pytest.fail("Combined Validation and income evidence must block before opening the workspace")

    monkeypatch.setattr(etf_research, "resolve_workspace", forbidden)
    args = SimpleNamespace(action="preview", validation_original_run="old", validation_evidence=True,
                           dataset="fixed", dividends="research")
    assert etf_research.dispatch(args) == 2
    assert "price-only" in json.loads(capsys.readouterr().out)["error"]


def test_public_fixed_synthetic_companion_remains_wide_and_does_not_fake_increment(roots, monkeypatch):
    from functools import partial

    from prajna_core.data.etf_income_sources import collect_fixture_income, fixture_income_revision
    from prajna_core.data.etf_personal_fixture import FIXTURE_NAME

    symbol = "510360"
    days = ["2024-02-12", "2024-02-13", "2024-02-14", "2024-02-15"]
    collect = partial(collect_fixture_income, recipe=FIXTURE_NAME)
    revision = fixture_income_revision(FIXTURE_NAME)
    initial = prepared.prepare_assets(roots, SOURCE, [symbol], days[:2], "synthetic", collect, no_checkpoint,
                                      source_revision=revision)
    assert initial["complete"] and initial["coverage"][symbol]["status"] == "verified_zero"

    def no_normalize(*args, **kwargs):
        pytest.fail("Wide historical companion must not reprocess the covered prefix")

    monkeypatch.setattr(prepared, "_normalize", no_normalize)
    with pytest.raises(IncomeScopeError, match="independently captured exact tail interval"):
        prepared.prepare_assets(roots, SOURCE, [symbol], days, "synthetic", collect, no_checkpoint,
                                source_revision=revision)
    assert prepared.resolve(roots, SOURCE, [symbol], days[:2], "synthetic", source_revision=revision,
                            checkpoint=no_checkpoint)["evidence_id"] == initial["evidence_id"]


def upcoming_prefix(symbol, first, last, *, kind, pay=TAIL[2]):
    # Both the cash settled in this window and a *different* known but not
    # yet ex-dividend entitlement exist in the authentic invented prefix.
    material = captured(symbol, first, last, kind=kind)
    raw = b"independent synthetic upcoming entitlement"
    key = sha256(raw).hexdigest()
    material["documents"][key] = raw
    material["info"]["announcements"].append({
        "symbol": symbol, "source": "https://www.sse.com.cn/synthetic/upcoming.pdf",
        "published_on": DAYS[3], "record_date": DAYS[-1], "ex_date": TAIL[0], "pay_date": pay,
        "amount_per_unit": "0.1", "document_sha256": key,
    })
    material["capture"] = {
        "history": page(symbol, ((DAYS[1], DAYS[-1], "0.2"), (DAYS[-1], pay, "0.1")), "0.3"),
        "hfq": factors(symbol, ((DAYS[0], "1", "0"), (DAYS[2], "1", "0.2"), (TAIL[0], "1", "0.3"))),
    }
    return material


def omitted_tail_zero(symbol, first, last, *, kind):
    material = tail_capture(symbol, first, last, kind=kind)
    material["info"]["announcements"] = []
    material["info"]["reports"][0].update(
        amount_per_unit="0", share_class="listed_etf", statement="no_cash_distribution", report_kind="interim")
    raw = b"independent invented listed identity"
    key = sha256(raw).hexdigest()
    material["documents"][key] = raw
    material["info"]["report_zero_identity"] = {
        **{name: material["info"][name] for name in ("listed_on", "exchange", "share_class")},
        "symbol": symbol, "source": "https://www.sse.com.cn/synthetic/listed.pdf",
        "published_on": material["info"]["listed_on"], "document_sha256": key,
    }
    material["capture"] = {"history": page(symbol, (), "0"), "hfq": factors(symbol, ((first, "1", "0"),))}
    return material


@pytest.mark.parametrize("pay,tail", [(TAIL[2], omitted_tail_zero), (TAIL[-1], tail_capture)])
def test_known_pending_future_ex_is_not_lost_when_tail_omits_it(roots, pay, tail):
    from functools import partial

    original = publish(roots, DAYS, partial(upcoming_prefix, pay=pay))
    assert original["complete"] and len(original["notices"]) == 1
    assert original["notices"][0]["ex_date"] == DAYS[2]
    assert TAIL[0] not in str(original) and pay not in str(original)
    before = {p: p.read_bytes() for p in roots.data.rglob("snapshot.json")}
    import json

    witnesses = [body["seam"] for raw in before.values() if isinstance(body := json.loads(raw), dict) and "seam" in body]
    assert witnesses == [{"scope": "synthetic_income_seam_v1", "left": "blocked", "right": "blocked"}] * 2
    assert all(TAIL[0].encode() not in raw and pay.encode() not in raw for raw in before.values())
    assert "seam" not in original["coverage"][SYMBOL]
    calls = []

    def count(*args, **kwargs):
        calls.append(True)
        return tail(*args, **kwargs)

    with pytest.raises(IncomeScopeError, match="crosses"):
        publish(roots, [*DAYS, *TAIL], count)
    assert not calls and all(p.read_bytes() == raw for p, raw in before.items())
    assert read(roots, DAYS)["evidence_id"] == original["evidence_id"]
    # A previously and independently prepared natural-date tail must also
    # fail closed at read-only resolution, not just at the writer seam.
    isolated = publish(roots, [TAIL_START, *TAIL], tail)
    assert isolated["complete"]
    with pytest.raises(IncomeScopeError, match="crosses"):
        read(roots, [*DAYS, *TAIL])
    assert read(roots, DAYS)["evidence_id"] == original["evidence_id"]


def test_legacy_single_segment_is_still_readable_but_has_no_join_witness(roots, monkeypatch):
    normalize = prepared._normalize

    def legacy(*args, **kwargs):
        # Exact original manifest/provenance shape from 45de: no new witness.
        return {key: value for key, value in normalize(*args, **kwargs).items() if key != "seam"}

    with monkeypatch.context() as previous:
        previous.setattr(prepared, "_normalize", legacy)
        initial = publish(roots, DAYS, captured)
    before = {p: p.read_bytes() for p in roots.data.rglob("snapshot.json")}
    assert read(roots, DAYS)["evidence_id"] == initial["evidence_id"]

    def no_collect(*args, **kwargs):
        pytest.fail("An old window with no seam witness must not start a suffix capture")

    with pytest.raises(IncomeScopeError, match="seam evidence"):
        publish(roots, [*DAYS, *TAIL], no_collect)
    assert all(p.read_bytes() == raw for p, raw in before.items())



def test_unverified_future_announcement_is_not_clear_seam_evidence(roots):
    # It lies entirely outside the current score period, so the old valid
    # price/dividend receipt remains usable. Its claimed original does not
    # exist in the new preparation, so its boundary is not certified clear.
    def unknown(symbol, first, last, *, kind):
        material = captured(symbol, first, last, kind=kind)
        material["info"]["announcements"].append({
            "symbol": symbol, "source": "https://www.sse.com.cn/synthetic/unavailable.pdf",
            "published_on": DAYS[3], "record_date": TAIL[1], "ex_date": TAIL[2], "pay_date": TAIL[-1],
            "amount_per_unit": "0.1", "document_sha256": "5" * 64,
        })
        return material

    original = publish(roots, DAYS, unknown)
    assert original["complete"] and len(original["notices"]) == 1
    with pytest.raises(IncomeScopeError, match="seam evidence"):
        publish(roots, [*DAYS, *TAIL], tail_capture)
    assert read(roots, DAYS)["evidence_id"] == original["evidence_id"]


def test_seam_flag_is_bound_to_normalized_provenance_not_an_unverified_manifest(roots):
    import json

    from prajna_core.data.etf_income_store import income_store

    publish(roots, DAYS, upcoming_prefix)
    manifest, = [p for p in roots.data.rglob("snapshot.json") if b'"day_refs":' in p.read_bytes()]
    body = json.loads(manifest.read_bytes())
    assert body["seam"]["right"] == "blocked"
    with income_store(roots, body["scope"], write=True) as store:
        store.publish({**body, "seam": {**body["seam"], "right": "clear"}, "supersedes": manifest.parent.parent.name})
    with pytest.raises(IncomeScopeError, match="provenance"):
        read(roots, DAYS)
