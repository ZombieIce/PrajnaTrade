"""Synthetic-only correction after an unsettled entitlement crosses a seam."""
import json
import os
import subprocess
import sys
from hashlib import sha256

import pytest
from test_prepared_etf_income import REVISION, SOURCE, captured, no_checkpoint
from test_prepared_etf_income import roots as roots
from test_prepared_etf_income_incremental import TAIL, tail_capture
from test_v2_etf_sina_income import DAYS, SYMBOL, page

from prajna_core.data.etf_income import DividendLedger
from prajna_core.data.etf_income_store import IncomeScopeError
from prajna_core.data.etf_prepared_income import prepare_assets, resolve

OTHER = "561580"
NEW = "2" * 64
DAYS_ALL = [*DAYS, *TAIL]


def crossing(symbol, first, last, *, kind, revision=None):
    material = captured(symbol, first, last, kind=kind)
    material["from"], material["through"] = first, last
    old = material["info"]["announcements"][0]
    old.update(pay_date=TAIL[2], source="https://www.sse.com.cn/synthetic/crossing.json")
    raw = b"invented crossing implementation"
    old["document_sha256"] = sha256(raw).hexdigest()
    material["documents"][old["document_sha256"]] = raw
    report = material["info"]["reports"][0]
    report.update(start=first, end=last)
    pay = TAIL[2]
    if revision:
        raw = b"invented linked payment correction"
        key = sha256(raw).hexdigest()
        material["documents"][key] = raw
        amendment = {**old, "stage": revision, "published_on": TAIL[0], "pay_date": TAIL[-1],
                     "source": "https://www.sse.com.cn/synthetic/amendment.json", "clearing_date": TAIL[2], "corrects": old["document_sha256"],
                     "document_sha256": key}
        material["info"]["announcements"].append(amendment)
        pay = amendment["pay_date"]
    material["capture"]["history"] = page(symbol, ((DAYS[1], pay, "0.2"),))
    return material


def test_spanning_revision_rebuilds_only_affected_asset(roots):
    initial = prepare_assets(roots, SOURCE, [SYMBOL], DAYS, "synthetic", crossing, no_checkpoint, source_revision=REVISION)
    assert initial["complete"]
    with pytest.raises(IncomeScopeError, match="crosses"):
        prepare_assets(roots, SOURCE, [SYMBOL], DAYS_ALL, "synthetic", tail_capture, no_checkpoint, source_revision=REVISION)
    prepare_assets(roots, SOURCE, [OTHER], DAYS, "synthetic", captured, no_checkpoint, source_revision=REVISION)
    unchanged = prepare_assets(roots, SOURCE, [OTHER], DAYS_ALL, "synthetic", tail_capture, no_checkpoint, source_revision=REVISION)
    assert unchanged["complete"]
    before = {p: p.read_bytes() for p in roots.data.rglob("snapshot.json")}
    calls = []

    def revised(symbol, first, last, *, kind):
        calls.append((symbol, first, last))
        return crossing(symbol, first, last, kind=kind, revision="correction")

    result = prepare_assets(roots, SOURCE, [SYMBOL, OTHER], DAYS_ALL, "synthetic", revised, no_checkpoint,
                            source_revision={SYMBOL: NEW, OTHER: REVISION}, rebuild_symbols=(SYMBOL,))
    assert result["complete"] and result["assets_prepared"] == result["assets_reused"] == 1
    assert calls == [(SYMBOL, DAYS[0], TAIL[-1])]
    assert all(p.read_bytes() == raw for p, raw in before.items())

    revisions = {SYMBOL: NEW, OTHER: REVISION}
    assert result["coverage"][OTHER] == unchanged["coverage"][OTHER]
    assert result["version"] != initial["version"]
    from prajna_core.adapters.legacy_v1 import for_decision

    notices = [n for n in result["notices"] if n["symbol"] == SYMBOL]
    assert len(notices) == 2 and len({n["event_id"] for n in notices}) == 1
    assert len(for_decision(notices, TAIL[0] + "T15:31:00+08:00")) == 1
    assert len(for_decision(notices, TAIL[1] + "T09:30:00+08:00")) == 2
    early = resolve(roots, SOURCE, [SYMBOL], [*DAYS, TAIL[0]], "synthetic", source_revision=NEW, checkpoint=no_checkpoint)
    assert [n["stage"] for n in early["notices"]] == ["implementation"]
    later = resolve(roots, SOURCE, [SYMBOL], TAIL[1:], "synthetic", source_revision=NEW, checkpoint=no_checkpoint)
    assert [n["stage"] for n in later["notices"]] == ["implementation", "correction"]
    ledger = DividendLedger({"notices": [n for n in result["notices"] if n["symbol"] == SYMBOL]}, DAYS[0])
    for day in DAYS_ALL:
        if day == TAIL[2]:  # original proposed date and revised clearing date, not investor cash
            assert ledger.opening_claims(day)[SYMBOL] == 20
        paid, state = ledger.close(day, {SYMBOL: 100 if day <= DAYS[1] else 0})
        assert paid == (20 if day == TAIL[-1] else 0)
        assert state["receivable"] == (20 if DAYS[2] <= day < TAIL[-1] else 0)
    assert ledger.paid_through_close == 20
    old = resolve(roots, SOURCE, [SYMBOL], DAYS, "synthetic", source_revision=REVISION, checkpoint=no_checkpoint)
    assert not old["complete"] and old["coverage"][SYMBOL]["reasons"] == ["prepared_source_revision_changed"]
    assert all(p.read_bytes() == raw for p, raw in before.items())

    # Reopen on a separate interpreter; neither collector nor normalizer may execute.
    code = """
import json, sys
from prajna_core.data import etf_prepared_income as p
from prajna_core.workspace.roots import resolve_workspace
roots, source, symbols, days, revisions, affected = sys.argv[1:]
def no_rebuild(*args, **kwargs):
    raise AssertionError('Unexpected collection or normalization')
p._normalize = no_rebuild
result = p.prepare_assets(resolve_workspace(roots), source, json.loads(symbols), json.loads(days), 'synthetic',
    no_rebuild, lambda: None, source_revision=json.loads(revisions), rebuild_symbols=(affected,))
print(json.dumps(result))
"""
    child = subprocess.run([sys.executable, "-c", code, str(roots.root), SOURCE, json.dumps([SYMBOL, OTHER]),
                            json.dumps(DAYS_ALL), json.dumps(revisions), SYMBOL], env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                           capture_output=True, text=True, check=True, timeout=20)
    repeated = json.loads(child.stdout)
    assert repeated["assets_prepared"] == 0 and repeated["assets_reused"] == 2
    assert repeated["evidence_id"] == result["evidence_id"]
    assert resolve(roots, SOURCE, [SYMBOL, OTHER], DAYS_ALL, "synthetic", source_revision=revisions,
                   checkpoint=no_checkpoint)["evidence_id"] == result["evidence_id"]


@pytest.mark.parametrize("kind,reason", [("withdrawal", "withdrawal_requires_reconciliation"),
                                          ("late", "payment_date_revision_pending")])
def test_spanning_missing_or_post_payment_correction_stays_uncovered(roots, kind, reason):
    initial = prepare_assets(roots, SOURCE, [SYMBOL], DAYS, "synthetic", crossing, no_checkpoint, source_revision=REVISION)
    before = {p: p.read_bytes() for p in roots.data.rglob("snapshot.json")}

    def revise(symbol, first, last, *, kind: str):
        material = crossing(symbol, first, last, kind=kind, revision="withdrawal" if reason.startswith("withdrawal") else "correction")
        if reason == "payment_date_revision_pending":
            material["info"]["announcements"][-1]["published_on"] = TAIL[3]
        return material

    result = prepare_assets(roots, SOURCE, [SYMBOL], DAYS_ALL, "synthetic", revise, no_checkpoint,
                            source_revision={SYMBOL: NEW}, rebuild_symbols=(SYMBOL,))
    assert not result["complete"] and result["notices"] == [] and result["coverage"][SYMBOL]["reasons"] == [reason]
    assert all(p.read_bytes() == raw for p, raw in before.items()) and initial["complete"]


def test_rebuild_without_linked_revision_does_not_replace_original(roots):
    initial = prepare_assets(roots, SOURCE, [SYMBOL], DAYS, "synthetic", crossing, no_checkpoint, source_revision=REVISION)
    before = {p: p.read_bytes() for p in roots.data.rglob("snapshot.json")}
    with pytest.raises(IncomeScopeError, match="issuer-linked"):
        prepare_assets(roots, SOURCE, [SYMBOL], DAYS_ALL, "synthetic", crossing, no_checkpoint,
                       source_revision={SYMBOL: NEW}, rebuild_symbols=(SYMBOL,))
    assert all(p.read_bytes() == raw for p, raw in before.items())
    assert resolve(roots, SOURCE, [SYMBOL], DAYS, "synthetic", source_revision=REVISION,
                   checkpoint=no_checkpoint)["evidence_id"] == initial["evidence_id"]


def two_entitlements(symbol, first, last, *, kind, revision=None, earlier=None):
    """An already-settled entitlement plus the still-unsettled crossing one."""
    from decimal import Decimal

    from test_v2_etf_sina_income import factors

    material = crossing(symbol, first, last, kind=kind, revision=revision)
    if earlier is None:
        return material
    amount = Decimal(earlier)
    raw = ("invented already-settled entitlement " + earlier).encode()
    key = sha256(raw).hexdigest()
    material["documents"][key] = raw
    material["info"]["announcements"].append({
        "published_on": "2025-03-16", "source": "https://www.sse.com.cn/synthetic/settled.json", "symbol": symbol,
        "record_date": DAYS[0], "ex_date": DAYS[1], "pay_date": DAYS[2], "amount_per_unit": earlier,
        "document_sha256": key,
    })
    total = format((amount + Decimal("0.2")).normalize(), "f")
    material["info"]["reports"][0]["amount_per_unit"] = total
    pay = TAIL[-1] if revision else TAIL[2]
    material["capture"] = {"history": page(symbol, ((DAYS[0], DAYS[2], earlier), (DAYS[1], pay, "0.2")), total),
                           "hfq": factors(symbol, (("2025-01-01", "1", "0"), (DAYS[1], "1", earlier),
                                                   (DAYS[2], "1", total)))}
    return material


@pytest.mark.parametrize("old_amount,new_amount", [("0.1", None), ("0.1", "0.11"), (None, "0.1")])
def test_crossing_revision_cannot_rewrite_unrelated_prefix_fact(roots, old_amount, new_amount):
    from functools import partial

    initial = prepare_assets(roots, SOURCE, [SYMBOL], DAYS, "synthetic", partial(two_entitlements, earlier=old_amount),
                             no_checkpoint, source_revision=REVISION)
    assert initial["complete"] and len(initial["notices"]) == (2 if old_amount else 1)
    before = {p: p.read_bytes() for p in roots.data.rglob("snapshot.json")}
    with pytest.raises(IncomeScopeError, match="prefix notice"):
        prepare_assets(roots, SOURCE, [SYMBOL], DAYS_ALL, "synthetic", partial(two_entitlements, earlier=new_amount, revision="correction"),
                       no_checkpoint, source_revision={SYMBOL: NEW}, rebuild_symbols=(SYMBOL,))
    assert all(p.read_bytes() == raw for p, raw in before.items())
    assert resolve(roots, SOURCE, [SYMBOL], DAYS, "synthetic", source_revision=REVISION,
                   checkpoint=no_checkpoint)["evidence_id"] == initial["evidence_id"]


def test_crossing_revision_preserves_both_entitlements_and_pays_exactly_once(roots):
    from functools import partial

    initial = prepare_assets(roots, SOURCE, [SYMBOL], DAYS, "synthetic", partial(two_entitlements, earlier="0.1"),
                             no_checkpoint, source_revision=REVISION)
    assert initial["complete"] and len(initial["notices"]) == 2
    result = prepare_assets(roots, SOURCE, [SYMBOL], DAYS_ALL, "synthetic", partial(two_entitlements, earlier="0.1", revision="correction"),
                            no_checkpoint, source_revision={SYMBOL: NEW}, rebuild_symbols=(SYMBOL,))
    assert result["complete"] and len(result["notices"]) == 3 and len({n["event_id"] for n in result["notices"]}) == 2
    early = resolve(roots, SOURCE, [SYMBOL], DAYS, "synthetic", source_revision=NEW, checkpoint=no_checkpoint)
    assert early["notices"] == initial["notices"]
    ledger = DividendLedger(result, DAYS[0])
    for day in DAYS_ALL:
        paid, state = ledger.close(day, {SYMBOL: 100 if day <= DAYS[1] else 0})
        assert paid == (10 if day == DAYS[2] else 20 if day == TAIL[-1] else 0)
        if DAYS[2] <= day < TAIL[-1]:
            assert state["receivable"] == 20
    assert ledger.paid_through_close == 30
