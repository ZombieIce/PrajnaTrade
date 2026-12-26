"""Invented distribution sources and owner/source-bound preparation."""

from hashlib import sha256

import pytest
from test_v2_etf_sina_income import DAYS, SYMBOL, factors, page, specimen

from prajna_core.data import etf_prepared_income as prepared
from prajna_core.data.etf_income_store import IncomeScopeError

SOURCE = "f" * 64
REVISION = "1" * 64


@pytest.fixture
def roots(tmp_path, isolated_market_roots):
    from test_v2_factor_fixed import record_workspace

    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    data = tmp_path / "PrajnaData"
    data.mkdir(mode=0o700)
    (data / "trusted_store").mkdir(mode=0o700)
    return resolve_workspace(tmp_path)


def captured(symbol, first, last, *, kind):
    info = specimen(symbol)
    docs = [b"synthetic report", b"synthetic notice", b"synthetic correction"]
    raw = {"history": page(symbol), "hfq": factors(symbol)}
    return {"info": info, "capture": raw, "documents": {sha256(doc).hexdigest(): doc for doc in docs},
            "kind": kind, "symbol": symbol, "from": DAYS[0], "through": DAYS[-1],
            "collected_on": "2025-04-02", "permission": "synthetic_only", "capture_rights": "synthetic_only"}


def no_checkpoint():
    pass


def test_once_only_and_source_bound_subset_with_two_cash_cases(roots):
    calls = []

    def collect(*args, **kwargs):
        calls.append(args[0])
        return captured(*args, **kwargs)

    symbols = [SYMBOL, "561580"]
    report = prepared.prepare_assets(roots, SOURCE, symbols, DAYS, "synthetic", collect, no_checkpoint,
                                     source_revision=REVISION)
    assert report["complete"] and report["assets_prepared"] == 2
    assert set(calls) == set(symbols)
    assert {n["symbol"] for n in report["notices"]} == set(symbols)
    assert all(n["record_date"] == DAYS[1] and n["ex_date"] == DAYS[2] and n["pay_date"] == DAYS[-1]
               and n["amount"] == "0.2" and n["amount_unit"] == "per_share" for n in report["notices"])
    assert all(n["date"] == "2025-03-16" and n["available_at"] == "2025-03-16T23:59:59.999999+08:00"
               for n in report["notices"])
    assert not report["formal_validation_eligible"] and not report["shadow_eligible"]
    assert report["tier"] == "personal_research_only"
    old = prepared.resolve(roots, SOURCE, symbols, DAYS, "synthetic", source_revision=REVISION,
                           checkpoint=no_checkpoint)
    assert old["version"] == report["version"] and old["notices"] == report["notices"]
    narrowed = prepared.prepare_assets(roots, SOURCE, [SYMBOL], DAYS[1:], "synthetic", collect, no_checkpoint,
                                       source_revision=REVISION)
    assert narrowed["assets_prepared"] == 0 and narrowed["assets_reused"] == 1 and len(calls) == 2
    assert narrowed["notices"][0]["amount"] == "0.2"
    before_ex = prepared.resolve(roots, SOURCE, [SYMBOL], DAYS[:2], "synthetic", source_revision=REVISION,
                                 checkpoint=no_checkpoint)
    assert before_ex["complete"] and before_ex["notices"] == []
    wrong_source = prepared.resolve(roots, "a" * 64, symbols, DAYS, "synthetic", source_revision=REVISION,
                                    checkpoint=no_checkpoint)
    assert not wrong_source["complete"] and wrong_source["notices"] == []
    real = prepared.prepare_assets(roots, SOURCE, symbols, DAYS, "real", collect, no_checkpoint,
                                   source_revision=REVISION)
    assert not real["complete"] and len(calls) == 2 and not real["version"]


def test_missing_asset_retries_only_missing_and_conflict_never_becomes_zero(roots):
    symbols = [SYMBOL, "561580"]
    calls = []

    def partial(symbol, *args, **kwargs):
        calls.append(symbol)
        if symbol == SYMBOL:
            raise ValueError("income unavailable")
        return captured(symbol, *args, **kwargs)

    report = prepared.prepare_assets(roots, SOURCE, symbols, DAYS, "synthetic", partial, no_checkpoint,
                                     source_revision=REVISION)
    assert report["uncovered_symbols"] == [SYMBOL] and report["assets_prepared"] == 1

    def conflict(symbol, *args, **kwargs):
        calls.append(symbol)
        result = captured(symbol, *args, **kwargs)
        result["capture"]["hfq"] = factors(symbol, (("2025-01-01", "1", "0"),))
        return result

    updated = prepared.prepare_assets(roots, SOURCE, symbols, DAYS, "synthetic", conflict, no_checkpoint,
                                      source_revision=REVISION)
    assert updated["assets_prepared"] == updated["assets_reused"] == 1
    assert calls.count("561580") == 1 and calls.count(SYMBOL) == 2
    assert not updated["complete"] and updated["coverage"][SYMBOL]["status"] == "incomplete"
    assert updated["coverage"][SYMBOL]["reasons"] == ["same_origin_distribution_conflict"]


def test_changed_source_revision_does_not_modify_old_manifest_and_resolves_current(roots):
    days = [*DAYS, "2025-03-24"]

    def original(*args, **kwargs):
        material = captured(*args, **kwargs)
        material["through"] = material["info"]["reports"][0]["end"] = days[-1]
        return material

    first = prepared.prepare_assets(roots, SOURCE, [SYMBOL], days, "synthetic", original, no_checkpoint,
                                    source_revision=REVISION)
    assert first["complete"]
    previous = {p: p.read_bytes() for p in roots.data.rglob("snapshot.json")}

    def correction(*args, **kwargs):
        material = original(*args, **kwargs)
        old = material["info"]["announcements"][0]
        raw = b"synthetic correction"
        key = sha256(raw).hexdigest()
        material["info"]["announcements"].append({**old, "stage": "correction", "published_on": DAYS[2],
                                                    "pay_date": days[-1], "corrects": old["document_sha256"],
                                                    "document_sha256": key})
        material["capture"]["history"] = page(SYMBOL, ((DAYS[1], days[-1], "0.2"),))
        return material

    revision = "2" * 64
    changed = prepared.prepare_assets(roots, SOURCE, [SYMBOL], days, "synthetic", correction, no_checkpoint,
                                      source_revision=revision)
    assert changed["complete"] and changed["version"] != first["version"]
    assert all(p.read_bytes() == raw for p, raw in previous.items())
    assert [n["stage"] for n in changed["notices"]] == ["implementation", "correction"]
    early = prepared.resolve(roots, SOURCE, [SYMBOL], DAYS[:3], "synthetic", source_revision=revision,
                             checkpoint=no_checkpoint)
    assert [n["stage"] for n in early["notices"]] == ["implementation"]
    late = prepared.resolve(roots, SOURCE, [SYMBOL], days[-1:], "synthetic", source_revision=revision,
                            checkpoint=no_checkpoint)
    assert [n["stage"] for n in late["notices"]] == ["implementation", "correction"]
    obsolete = prepared.resolve(roots, SOURCE, [SYMBOL], days, "synthetic", source_revision=REVISION,
                                checkpoint=no_checkpoint)
    assert not obsolete["complete"] and obsolete["coverage"][SYMBOL]["reasons"] == ["prepared_source_revision_changed"]

    from prajna_core.data.etf_income import DividendLedger

    for evidence, pay_date in ((first, DAYS[-1]), (changed, days[-1])):
        ledger = DividendLedger(evidence, days[0])
        for day in days:
            paid, state = ledger.close(day, {SYMBOL: 100})
            assert paid == (20 if day == pay_date else 0)
            assert state["receivable"] == (20 if DAYS[2] <= day < pay_date else 0)

    def withdrawn(*args, **kwargs):
        material = correction(*args, **kwargs)
        material["info"]["announcements"][1]["stage"] = "withdrawal"
        return material

    withdrawn_result = prepared.prepare_assets(roots, SOURCE, [SYMBOL], days, "synthetic", withdrawn,
                                               no_checkpoint, source_revision="3" * 64)
    assert not withdrawn_result["complete"]
    assert withdrawn_result["coverage"][SYMBOL]["reasons"] == ["withdrawal_requires_reconciliation"]
    assert all(p.read_bytes() == raw for p, raw in previous.items())


def test_owner_current_view_checkpoint_prevents_publication(roots):
    checkpoints = []

    def revoked():
        checkpoints.append(None)
        if len(checkpoints) == 2:
            raise ValueError("revoked")

    with pytest.raises(ValueError, match="revoked"):
        prepared.prepare_assets(roots, SOURCE, [SYMBOL], DAYS, "synthetic", captured, revoked,
                                source_revision=REVISION)
    result = prepared.resolve(roots, SOURCE, [SYMBOL], DAYS, "synthetic", source_revision=REVISION,
                              checkpoint=no_checkpoint)
    assert not result["complete"] and result["version"] is None


def test_overlapping_expansion_never_refetches_the_covered_window(roots):
    calls = []

    def collect(*args, **kwargs):
        calls.append(args)
        return captured(*args, **kwargs)

    assert prepared.prepare_assets(roots, SOURCE, [SYMBOL], DAYS[:3], "synthetic", collect, no_checkpoint,
                                   source_revision=REVISION)["complete"]
    with pytest.raises(IncomeScopeError, match="partially covered"):
        prepared.prepare_assets(roots, SOURCE, [SYMBOL], DAYS, "synthetic", collect, no_checkpoint,
                                source_revision=REVISION)
    assert len(calls) == 1


def test_short_fixed_fixture_has_explicit_zero_and_cash_companions(roots):
    from functools import partial

    from prajna_core.data.etf_income_sources import collect_fixture_income, fixture_income_revision
    from prajna_core.data.etf_personal_fixture import FIXTURE_NAME, fixture_symbols

    symbols = fixture_symbols(FIXTURE_NAME)
    from datetime import date, timedelta
    start = date.fromisoformat("2024-02-12")
    days = [(start + timedelta(days=i)).isoformat() for i in range(25)
            if (start + timedelta(days=i)).weekday() < 5]
    result = prepared.prepare_assets(roots, SOURCE, symbols, days, "synthetic",
                                     partial(collect_fixture_income, recipe=FIXTURE_NAME), no_checkpoint,
                                     source_revision=fixture_income_revision(FIXTURE_NAME))
    assert result["complete"] and result["assets_prepared"] == 13
    assert {n["symbol"] for n in result["notices"]} == {"511260", "515080"}
    assert all(row["zero_basis"] == "issuer_reports_with_factor_check" for row in result["coverage"].values()
               if row["status"] == "verified_zero")


def test_four_invented_original_window_zero_cases_and_share_split_not_cash(roots):
    symbols = ["510360", "513500", "511010", "518880"]
    days = ["2020-11-05", "2022-03-29", "2025-02-18"]

    def reports(symbol, first, last, *, kind):
        docs = {}
        info = {"exchange": "SSE", "listed_on": "2020-01-01", "share_class": "listed_etf",
                "currency": "CNY", "reports": [], "announcements": []}

        def add(role, published, fields):
            raw = f"invented {symbol} {role}".encode()
            key = sha256(raw).hexdigest()
            docs[key] = raw
            return {"symbol": symbol, "published_on": published, "document_sha256": key,
                    "source": f"https://www.sse.com.cn/synthetic/{symbol}/{role}.pdf", **fields}

        info["report_zero_identity"] = add("listed", "2020-01-01", {
            key: info[key] for key in ("listed_on", "exchange", "share_class")
        })
        for year in range(2020, 2026):
            start = f"{year}-01-01"
            end = f"{year}-12-31" if year < 2025 else "2025-06-30"
            info["reports"].append(add(f"period-{year}", end, {
                "start": start, "end": end, "amount_per_unit": "0", "share_class": "listed_etf",
                "report_kind": "annual" if year < 2025 else "interim", "statement": "no_cash_distribution",
            }))
        values = [("2020-01-01", "1", "0")]
        if symbol == "513500":
            values.append(("2022-03-29", "2", "0"))
        return {"kind": kind, "symbol": symbol, "from": first, "through": last,
                "info": info, "documents": docs, "capture": {"history": page(symbol, (), "0"),
                                                               "hfq": factors(symbol, values)},
                "collected_on": "2025-07-01", "permission": "synthetic_only", "capture_rights": "synthetic_only"}

    result = prepared.prepare_assets(roots, SOURCE, symbols, days, "synthetic", reports, no_checkpoint,
                                     source_revision=REVISION)
    assert result["complete"] and result["notices"] == []
    assert all(row["status"] == "verified_zero" and row["zero_basis"] == "issuer_reports_with_factor_check"
               for row in result["coverage"].values())

    def missing_report(symbol, *args, **kwargs):
        material = reports(symbol, *args, **kwargs)
        if symbol == "513500":
            material["info"]["reports"].pop(1)
        return material

    changed = prepared.prepare_assets(roots, SOURCE, symbols, days, "synthetic", missing_report, no_checkpoint,
                                      source_revision="2" * 64)
    assert changed["uncovered_symbols"] == ["513500"] and not changed["complete"]
    assert changed["coverage"]["513500"]["status"] == "incomplete"


def test_ready_snapshot_and_notice_corruption_never_becomes_zero(roots):
    result = prepared.prepare_assets(roots, SOURCE, [SYMBOL], DAYS, "synthetic", captured, no_checkpoint,
                                     source_revision=REVISION)
    assert result["complete"]
    notice_file, = [p for p in roots.data.rglob("snapshot.json") if p.read_bytes().startswith(b"[")]
    notice_file.write_bytes(b"[]")
    with pytest.raises(IncomeScopeError, match="changed"):
        prepared.resolve(roots, SOURCE, [SYMBOL], DAYS, "synthetic", source_revision=REVISION,
                         checkpoint=no_checkpoint)


def test_interrupted_prepared_publication_is_not_selectable_and_retries(roots, monkeypatch):
    import os

    mkdir = os.mkdir
    failed = []
    def interrupt(name, *args, dir_fd=None, **kwargs):
        if isinstance(name, str) and name.startswith(".ready-") and dir_fd is not None:
            generation = ".generation-" + name.removeprefix(".ready-")
            parent = os.open(generation, os.O_RDONLY | os.O_DIRECTORY, dir_fd=dir_fd)
            try:
                fd = os.open("snapshot.json", os.O_RDONLY, dir_fd=parent)
                with os.fdopen(fd, "rb") as stream:
                    if b'"day_refs":' in stream.read():
                        failed.append(name)
                        raise InterruptedError("simulated stop before income manifest is visible")
            finally:
                os.close(parent)
        return mkdir(name, *args, dir_fd=dir_fd, **kwargs)

    monkeypatch.setattr(os, "mkdir", interrupt)
    with pytest.raises(InterruptedError):
        prepared.prepare_assets(roots, SOURCE, [SYMBOL], DAYS, "synthetic", captured, no_checkpoint,
                                source_revision=REVISION)
    assert len(failed) == 1
    unreadable = prepared.resolve(roots, SOURCE, [SYMBOL], DAYS, "synthetic", source_revision=REVISION,
                                  checkpoint=no_checkpoint)
    assert not unreadable["complete"] and unreadable["version"] is None
    monkeypatch.setattr(os, "mkdir", mkdir)
    recovered = prepared.prepare_assets(roots, SOURCE, [SYMBOL], DAYS, "synthetic", captured, no_checkpoint,
                                        source_revision=REVISION)
    assert recovered["complete"]


@pytest.mark.parametrize("symbol,status", [("515080", "events"), ("510360", "verified_zero")])
@pytest.mark.parametrize("damage", ["missing", "changed", "source_revision", "status", "symbol",
                                     "data_kind", "from", "through", "zero_basis"])
def test_required_normalized_provenance_is_verified_even_without_notices(roots, symbol, status, damage):
    import json
    from functools import partial

    from prajna_core.data.etf_income_sources import collect_fixture_income, fixture_income_revision
    from prajna_core.data.etf_income_store import income_store
    from prajna_core.data.etf_personal_fixture import FIXTURE_NAME

    days = ["2024-02-12", "2024-02-29", "2024-03-01", "2024-03-04"]
    revision = fixture_income_revision(FIXTURE_NAME)
    collect = partial(collect_fixture_income, recipe=FIXTURE_NAME)
    initial = prepared.prepare_assets(roots, SOURCE, [symbol], days, "synthetic", collect, no_checkpoint,
                                      source_revision=revision)
    assert initial["complete"] and initial["coverage"][symbol]["status"] == status
    assert bool(initial["notices"]) == (status == "events")
    coverage = initial["coverage"][symbol]
    assert "source_hashes" not in coverage and "period_checks" not in coverage and "listed_identity" not in coverage
    replay = prepared.resolve(roots, SOURCE, [symbol], days, "synthetic", source_revision=revision,
                              checkpoint=no_checkpoint)
    assert replay["evidence_id"] == initial["evidence_id"]

    provenance_file, = [p for p in roots.data.rglob("snapshot.json") if p.parent.parent.name == coverage["provenance_id"]]
    if damage == "missing":
        provenance_file.unlink()
    elif damage == "changed":
        provenance_file.write_bytes(b"{}")
    else:
        body_file, = [p for p in roots.data.rglob("snapshot.json") if b'"day_refs":' in p.read_bytes()]
        body = json.loads(body_file.read_bytes())
        scope = body["scope"]
        # A different valid digest in the same owner/symbol store must not
        # stand in for the normalization of this specific manifest.
        wrong_value = {
            "source_revision": "0" * 64, "status": "incomplete", "symbol": "561580",
            "data_kind": "real", "from": "2024-02-13", "through": "2024-03-05",
            "zero_basis": "unverified_zero_basis",
        }[damage]
        with income_store(roots, {**scope, "object": "provenance"}, write=True) as store:
            receipt = store.read(body["provenance"])
            wrong_id = store.publish({**receipt, damage: wrong_value})
        with income_store(roots, scope, write=True) as store:
            store.publish({**body, "provenance": wrong_id, "supersedes": body_file.parent.parent.name})

    def must_not_collect(*args, **kwargs):
        pytest.fail("Covered evidence reuse must not collect again")

    with pytest.raises(IncomeScopeError):
        prepared.resolve(roots, SOURCE, [symbol], days, "synthetic", source_revision=revision,
                         checkpoint=no_checkpoint)
    with pytest.raises(IncomeScopeError):
        prepared.prepare_assets(roots, SOURCE, [symbol], days, "synthetic", must_not_collect, no_checkpoint,
                                source_revision=revision)
