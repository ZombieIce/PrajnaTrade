"""Ordinary Data reads approved offline issuer notices once, not each named study."""
import json
import re
from datetime import datetime
from hashlib import sha256

import pytest

from prajna import etf_window
from prajna.data.maintenance import maintain, prepare

S, Z = "510300", "510500"
D = ["2025-01-" + d for d in ("02", "03", "06", "07", "08", "09", "10")]
AT = "2025-01-15T17:00:00+08:00"


def setup(root, groups=(D[:3], D[3:])):
    inbox = root / ".prajna" / "intake"
    inbox.mkdir(mode=0o700, parents=True)
    inbox.parent.chmod(0o700)
    prices = []
    for s in (S, Z):
        for group in groups:
            p = inbox / f"{s}-{group[0]}.json"
            p.write_text(json.dumps({"code": 0, "data": {"sh"+s: {"day": [
                [d, "10", "10", "10", "10", "12"] for d in group]}}}))
            meta = dict(symbol=s, days=group, received=AT, approved=AT)
            prices.extend([dict(meta, kind="tencent", path=p.name, sha256=sha256(p.read_bytes()).hexdigest()),
                           dict(meta, kind="status", suspended=[False]*len(group), evidence="c"*64)])
    return inbox, prices


def notice(folder, name, **overrides):
    row = dict(symbol=S, source_role="issuer_announcement", source="synthetic-issuer",
               security_class="listed_etf", currency="CNY", event_id="a", implementation_reference="a-ref",
               stage="implementation", date=D[1], available_at=D[1]+"T12:00:00+08:00", collected_at=AT,
               availability_evidence="a"*64, record_date=D[2], ex_date=D[3], pay_date=D[5],
               amount_unit="per_10_shares", amount=2)
    path = folder / (name+".json")
    path.write_text(json.dumps(dict(row, **overrides)))
    return dict(path=path.name, sha256=sha256(path.read_bytes()).hexdigest())


def review(s, days, *notices):
    return dict(symbol=s, days=days, evidence=("c" if s == S else "d")*64, notices=list(notices))


def plan(folder, name, prices, days, reviews, base=None, *, symbols=(S, Z)):
    declaration = dict(name=name, etf=True, active=True, deliveries=[p for p in prices if p["symbol"] in symbols and set(p["days"]) <= set(days)],
                       admission=dict(symbols=list(symbols), warmup=days[:1], development=days[1:],
                                      approved=AT, data_kind="synthetic"),
                       terms=dict(reviews=reviews, **({"base": base} if base else {})))
    path = folder / (name+".json")
    path.touch(mode=0o600)
    path.write_text(json.dumps(declaration))


def read(root, w, day, s=S):
    return etf_window.read_terms(root, w, [s], [day], as_of=datetime.fromisoformat(day+"T16:00:00+08:00"),
                                 limits=False, check=lambda: True)[1]


def test_first_increment_correction_withdrawal_restart_and_old_view(tmp_path):
    inbox, prices = setup(tmp_path)
    original = notice(inbox, "original")
    plan(inbox, "first", prices, D[:3], [review(S, D[:3], original, original), review(Z, D[:3])])
    first = prepare(tmp_path, "first", etf=True)
    assert [f["amount"] for f in read(tmp_path, first, D[2])] == [2]
    assert read(tmp_path, first, D[2], Z) == []
    (inbox / original["path"]).unlink()
    assert maintain(tmp_path, "first", etf=True, action="update") == first["snapshot"]
    plan(inbox, "extended", prices, D, [review(s, D[3:]) for s in (S, Z)], "first")
    extended = prepare(tmp_path, "extended", etf=True)
    assert [f["amount"] for f in read(tmp_path, extended, D[5])] == [2]
    correction = notice(inbox, "revision", stage="correction", amount=3, date=D[6],
                        available_at=D[6]+"T12:00:00+08:00", availability_evidence="b"*64)
    plan(inbox, "amended", prices, D, [review(S, [D[6]], correction)], "extended")
    amended = prepare(tmp_path, "amended", etf=True)
    assert read(tmp_path, extended, D[6]) == []
    assert [f["amount"] for f in read(tmp_path, amended, D[6])] == [2, 3]
    assert [f["amount"] for f in read(tmp_path, amended, D[5])] == [2]
    assert amended["stock_terms"] != extended["stock_terms"]
    cancel = notice(inbox, "withdrawal-notice", stage="cancellation", amount=0, date=D[6],
                    available_at=D[6]+"T14:00:00+08:00", availability_evidence="f"*64)
    plan(inbox, "withdrawn", prices, D, [review(S, [D[6]], cancel)], "amended")
    cancelled = prepare(tmp_path, "withdrawn", etf=True)
    with pytest.raises(ValueError, match="Cancelled"):
        read(tmp_path, cancelled, D[6])
    assert [f["amount"] for f in read(tmp_path, amended, D[6])] == [2, 3]


def test_unreviewed_conflicting_changed_or_interrupted_inputs_never_publish(tmp_path, monkeypatch):
    """A failed attempt may leave unreferenced immutable content, never a named term index."""
    from prajna.data import stock_terms
    from prajna.data.daily_lake import DailyLake

    inbox, prices = setup(tmp_path)
    original = notice(inbox, "original")
    def state(name):
        return (tmp_path / ".prajna/price-windows" / (name+".json")).exists()
    plan(inbox, "unknown", prices, D, [review(S, D, original)])
    with pytest.raises(ValueError, match=rf"Missing reviewed.*{Z}: 7/7 sessions.*{D[0]}.*{D[-1]}"):
        prepare(tmp_path, "unknown", etf=True)
    assert not state("unknown")
    path = inbox / original["path"]
    raw = path.read_bytes()
    path.write_bytes(raw+b" ")
    complete = [review(S, D, original), review(Z, D)]
    plan(inbox, "attempt", prices, D, complete)
    with pytest.raises(ValueError, match="Changed issuer notice source"):
        prepare(tmp_path, "attempt", etf=True)
    assert not state("attempt")
    path.write_bytes(raw)
    conflict = notice(inbox, "other", amount=4)
    plan(inbox, "conflict", prices, D, [review(S, D, original, conflict), review(Z, D)])
    with pytest.raises(ValueError, match="Ambiguous"):
        prepare(tmp_path, "conflict", etf=True)
    assert not state("conflict")
    store = stock_terms.store_term
    def stop(*args):
        store(*args)
        raise OSError("interrupted before terms publication")
    monkeypatch.setattr(stock_terms, "store_term", stop)
    with pytest.raises(OSError, match="interrupted"):
        prepare(tmp_path, "attempt", etf=True)
    assert not state("attempt")
    with DailyLake(tmp_path / "PrajnaData", lambda *_: False).connect() as c:
        assert "stock_terms" not in {r[0] for r in c.execute("show tables").fetchall()}
    monkeypatch.setattr(stock_terms, "store_term", store)
    recovered = prepare(tmp_path, "attempt", etf=True)
    assert [r["amount"] for r in read(tmp_path, recovered, D[2])] == [2]
    assert prepare(tmp_path, "attempt", etf=True)["stock_terms"] == recovered["stock_terms"]


def test_spanning_revision_only_reads_changed_member_and_never_backdates(tmp_path, monkeypatch):
    from prajna.clock import cutoff
    from prajna.data import stock_terms
    from prajna.data.daily_lake import DailyLake
    from prajna.engine import entitlements

    inbox, prices = setup(tmp_path)
    one, two = notice(inbox, "first-notice"), notice(inbox, "other-notice", symbol=Z, availability_evidence="e"*64)
    plan(inbox, "first", prices, D, [review(S, D, one), review(Z, D, two)])
    first = prepare(tmp_path, "first", etf=True)
    lake = DailyLake(tmp_path / "PrajnaData", lambda *_: True)
    def index(w):
        with lake.connect() as c:
            return json.loads(c.execute("select metadata from stock_terms where id=?", [w["stock_terms"]]).fetchone()[0])
    old = index(first)
    keep, = [h for h, v in old["entries"].items() if v[0] == Z]
    late = notice(inbox, "late", date=D[2], available_at=D[2]+"T20:00:00+08:00",
                  event_id="late", implementation_reference="late-ref", availability_evidence="c"*64)
    plan(inbox, "supplement", prices, D, [review(S, [D[2]], late)], "first")
    actual = stock_terms.read_local_packet_at
    opened = []
    def count(fd, name, kind):
        opened.append(name)
        return actual(fd, name, kind)
    monkeypatch.setattr(stock_terms, "read_local_packet_at", count)
    new = prepare(tmp_path, "supplement", etf=True)
    assert keep+".json" not in opened
    current = index(new)
    assert current["coverage"][Z] == old["coverage"][Z]
    assert current["entries"][keep] == old["entries"][keep]
    assert [r["event_id"] for r in read(tmp_path, new, D[2])] == ["a"]
    facts = read(tmp_path, new, D[3])
    with pytest.raises(ValueError, match="Late implementation"):
        entitlements(facts, cutoff(D[3], "close"))
    assert [r["event_id"] for r in read(tmp_path, first, D[3])] == ["a"]


def test_malformed_empty_notices_never_prove_zero(tmp_path):
    inbox, prices = setup(tmp_path)
    for malformed in ({}, "", None, False):
        wrong = dict(review(S, D), notices=malformed)
        plan(inbox, "unknown", prices, D, [wrong, review(Z, D)])
        with pytest.raises(ValueError, match="explicit notice list"):
            prepare(tmp_path, "unknown", etf=True)
        assert not (tmp_path / ".prajna/price-windows/unknown.json").exists()


def test_historical_intake_never_overrides_strict_terms(tmp_path):
    from datetime import UTC, date

    from prajna.data import stock_terms
    from prajna.data.daily_lake import DailyLake

    inbox, prices = setup(tmp_path)
    original = notice(inbox, "original")
    plan(inbox, "first", prices, D, [review(S, D, original), review(Z, D)])
    first = prepare(tmp_path, "first", etf=True)
    lake = DailyLake(tmp_path / "PrajnaData", lambda *_: True)
    fact = json.loads((inbox / original["path"]).read_text())
    dates = list(map(date.fromisoformat, D))
    with lake.writer():
        receipt = stock_terms.publish(lake, [S, Z], dates, {S:"d"*64, Z:"e"*64}, [fact], lake.scope)
    strict = dict(first, stock_terms=receipt["id"], snapshot=receipt["snapshot"])
    correction = notice(inbox, "revision", stage="correction", amount=3, date=D[-1],
                        available_at=D[-1]+"T12:00:00+08:00", availability_evidence="b"*64)
    plan(inbox, "supplement", prices, D, [review(S, [D[-1]], correction)], "first")
    new = prepare(tmp_path, "supplement", etf=True)

    def forward(w):
        return stock_terms.read(lake, w, [S], D, as_of=datetime.now(UTC), forward=True,
                                check=lambda: True, limits=False)[1]

    assert forward(strict) == [fact]
    with pytest.raises(PermissionError, match="Historical"):
        forward(new)
    with lake.writer():
        stock_terms.publish(lake, [S, Z], dates, {S:"d"*64, Z:"e"*64},
                            [fact, json.loads((inbox / correction["path"]).read_text())], lake.scope)
    with pytest.raises(PermissionError, match="Newer issuer evidence"):
        forward(strict)


def test_future_record_date_only_locks_on_extended_session(tmp_path, monkeypatch):
    from datetime import UTC
    from decimal import Decimal

    from prajna.clock import cutoff
    from prajna.data import stock_terms
    from prajna.data.daily_lake import DailyLake
    from prajna.engine import entitlements, initial, step

    inbox, prices = setup(tmp_path)
    original = notice(inbox, "future-notice", record_date=D[3], ex_date=D[4], pay_date=D[5])
    plan(inbox, "future", prices, D[:3], [review(S, D[:3], original, original), review(Z, D[:3])])
    first = prepare(tmp_path, "future", etf=True)
    lake = DailyLake(tmp_path / "PrajnaData", lambda *_: True)
    folder = stock_terms.folder_path(lake)
    before = set(folder.iterdir())
    assert len(before) == 1
    (inbox / original["path"]).unlink()
    assert maintain(tmp_path, "future", etf=True, action="update") == first["snapshot"]
    assert set(folder.iterdir()) == before

    opened = []
    actual = stock_terms.read_local_packet_at

    def count(fd, name, kind):
        opened.append(name)
        return actual(fd, name, kind)

    monkeypatch.setattr(stock_terms, "read_local_packet_at", count)
    plan(inbox, "extended", prices, D, [review(s, D[3:]) for s in (S, Z)], "future")
    extended = prepare(tmp_path, "extended", etf=True)
    assert opened == [] and set(folder.iterdir()) == before
    assert extended["stock_terms"] != first["stock_terms"]

    revision = notice(inbox, "correction", stage="correction", amount=3, date=D[6],
                      available_at=D[6]+"T12:00:00+08:00", availability_evidence="b"*64,
                      record_date=D[3], ex_date=D[4], pay_date=D[5])
    plan(inbox, "amended", prices, D, [review(S, [D[6]], revision)], "extended")
    amended = prepare(tmp_path, "amended", etf=True)
    assert len(set(folder.iterdir()) - before) == 1
    assert read(tmp_path, extended, D[6]) == []

    state = initial("2200", lot=100, fee_rate=0, min_commission="2")
    held = None
    for i, day in enumerate(D[1:], 1):
        window = first if i < 3 else amended
        state = step(state, day, "open", {S: 10})
        facts = read(tmp_path, window, day)
        terms = entitlements(facts, cutoff(day, "close"), cutoff(D[i-1], "close"))
        target = {S: "1"} if i == 1 else {} if i == 3 else None
        state = step(state, day, "close", {S: 10}, target, **terms)
        if i < 3:
            assert facts == [] and not state["locked"] and not state["receivables"]
        elif i == 3:
            held = Decimal(state["positions"][S])
            assert held > 0
            assert len(state["locked"]) == 1
            assert Decimal(state["locked"][0]["quantity"]) == held
        elif i == 4:
            assert not state["positions"] and not state["locked"]
            assert Decimal(state["receivables"][0]["amount"]) == held * Decimal(".2")
        elif i >= 5:
            assert not state["positions"] and not state["receivables"]
            assert Decimal(state["paid"]) == held * Decimal(".2" if i == 5 else ".1")
    assert len(state["settled_claims"]) == 1
    assert Decimal(state["settled_claims"][0]["amount"]) == held * Decimal(".3")
    assert read(tmp_path, first, D[2]) == []

    with pytest.raises(PermissionError, match="Historical"):
        stock_terms.read(lake, amended, [S], D, as_of=datetime.now(UTC),
                         forward=True, check=lambda: True, limits=False)


def test_future_non_session_and_incomplete_review_fail_on_extension(tmp_path):
    inbox, prices = setup(tmp_path, (D[:2], D[2:]))
    original = notice(inbox, "future-notice", record_date="2025-01-05", ex_date=D[2], pay_date=D[3])
    plan(inbox, "future", prices, D[:2], [review(S, D[:2], original), review(Z, D[:2])])
    first = prepare(tmp_path, "future", etf=True)

    plan(inbox, "unknown", prices, D, [review(S, D[2:])], "future")
    with pytest.raises(ValueError, match=rf"Missing reviewed.*{Z}: 5/7 sessions.*{D[2]}.*{D[-1]}"):
        prepare(tmp_path, "unknown", etf=True)
    plan(inbox, "extended", prices, D, [review(s, D[2:]) for s in (S, Z)], "future")
    with pytest.raises(ValueError, match="Announced record date"):
        prepare(tmp_path, "extended", etf=True)
    assert read(tmp_path, first, D[1]) == []
    assert not (tmp_path / ".prajna/price-windows/extended.json").exists()


def listed_table(folder, ref="IN001", *, correction=False, **replace):
    # A fictional issuer's complete, single-class UTF-8 table, not a real downloaded announcement or PDF.
    title = "合成示范交易型开放式指数证券投资基金收益分配" + ("更正" if correction else "") + "公告"
    cells = {"基金主代码": S, "公告编号": ref,
             **({"原实施公告编号": "IN001"} if correction else {}),
             "本次分红方案（单位：人民币元/10份）": "3.00" if correction else "2.00",
             "权益登记日（场内）": D[2], "除息日（场内）": D[3],
             "红利发放日（场内）": D[5], "红利发放日（场外）": D[4], "资金划拨日": D[3]}
    raw = "\n".join([title, *(f"{key}：{value}" for key, value in (cells | replace).items())]).encode()
    path = folder / (ref + ".txt")
    path.write_bytes(raw)
    return dict(path=path.name, sha256=sha256(raw).hexdigest(), format="listed_etf_dividend_v1",
                source="synthetic-issuer", available_at=(D[6] if correction else D[1])+"T12:00:00+08:00",
                collected_at=AT, availability_evidence=("b" if correction else "a")*64)


def test_reviewed_native_table_increment_and_immutable_readback(tmp_path, monkeypatch, source_notice):
    from prajna.data import stock_terms
    from prajna.data.daily_lake import DailyLake

    inbox, prices = setup(tmp_path)
    original = source_notice(inbox)
    seen = []
    read_packet = stock_terms.read_local_packet_at

    def observed(*args):
        seen.append(args[1])
        return read_packet(*args)
    monkeypatch.setattr(stock_terms, "read_local_packet_at", observed)
    plan(inbox, "initial", prices, D, [review(S, D, original, original), review(Z, D)])
    first = prepare(tmp_path, "initial", etf=True)
    assert seen.count(original["path"]) == 1
    facts = read(tmp_path, first, D[2])
    assert len(facts) == 1
    row, = facts
    assert (row["security_class"], row["amount"], row["amount_unit"]) == ("listed_etf", 2, "per_10_shares")
    assert [row[k] for k in ("record_date", "ex_date", "pay_date", "collected_at", "source_sha256")] == [
        D[2], D[3], D[5], AT, original["sha256"]]
    assert read(tmp_path, first, D[2], Z) == []  # Explicit complete, empty review only.
    objects = stock_terms.folder_path(DailyLake(tmp_path/"PrajnaData", lambda *_: True))
    initial = set(objects.iterdir())
    assert len(initial) == 1
    (inbox/original["path"]).unlink()
    seen.clear()
    assert maintain(tmp_path, "initial", etf=True, action="update") == first["snapshot"]
    assert not seen and set(objects.iterdir()) == initial

    amended = source_notice(inbox, "CO002", correction=True)
    plan(inbox, "amended", prices, D, [review(S, [D[6]], amended)], "initial")
    second = prepare(tmp_path, "amended", etf=True)
    assert seen.count(amended["path"]) == 1 and original["path"] not in seen
    assert len(set(objects.iterdir()) - initial) == 1
    assert [f["amount"] for f in read(tmp_path, second, D[6])] == [2, 3]
    assert [f["amount"] for f in read(tmp_path, first, D[2])] == [2]

    moved = source_notice(inbox, "CO003", correction=True, **{"除息日（场内）": D[4]})
    plan(inbox, "unlinked", prices, D, [review(S, [D[6]], moved)], "initial")
    with pytest.raises(ValueError, match="Unlinked or changed entitlement dates"):
        prepare(tmp_path, "unlinked", etf=True)
    assert not (inbox.parent/"price-windows/unlinked.json").exists()
    assert read(tmp_path, second, D[6], Z) == []


@pytest.mark.parametrize(("before", "after"), [
    ("红利发放日（场内）", "红利发放日（场外）"),    # Clearing or OTC payment is not listed-holder payment.
    ("权益登记日（场内）", "权益登记日（A类）"),
    ("基金主代码：510300", "基金主代码：161505"),
    ("人民币元/10份", "人民币元/100份"),
    ("人民币元/10份", "美元/10份"),
    ("：2.00", "：0"),
    ("2025-01-09", "2025-01-09 或 2025-01-10"),
    ("公告编号：IN001", "公告编号：IN001\n公告编号：IN002"),
    ("红利发放日（场外）：2025-01-08", "红利发放日（场外）：2025-01-08；场内日期待确认"),
    ("证券投资基金收益分配公告", "证券投资基金收益分配预案"),
])
def test_native_table_rejects_ambiguous_or_non_listed_evidence(tmp_path, before, after):
    from prajna.data.etf_disclosure import reviewed_notice
    item = listed_table(tmp_path)
    text = (tmp_path / item["path"]).read_text()
    assert before in text
    with pytest.raises(ValueError):
        reviewed_notice(text.replace(before, after).encode(), item, S)


def test_native_table_requires_real_receipt_and_scope(tmp_path):
    from prajna.data.etf_disclosure import reviewed_notice

    inbox, prices = setup(tmp_path)
    item = listed_table(inbox)
    raw = (inbox / item["path"]).read_bytes().replace("人民币元/10份".encode(), "人民币元/份".encode())
    per_share = reviewed_notice(raw, dict(item, sha256=sha256(raw).hexdigest()), S)
    assert (per_share["amount_unit"], per_share["amount"]) == ("per_share", 2)
    with pytest.raises(ValueError, match="receipt"):
        reviewed_notice(raw, {k:v for k, v in item.items() if k != "collected_at"}, S)
    plan(inbox, "unknown", prices, D, [review(S, D, item)])
    with pytest.raises(ValueError, match=rf"Missing reviewed.*{Z}: 7/7 sessions.*{D[0]}.*{D[-1]}"):
        prepare(tmp_path, "unknown", etf=True)
    plan(inbox, "late", prices, D, [review(S, D, dict(item, collected_at="2025-01-16T15:00:00+08:00")), review(Z, D)])
    with pytest.raises(PermissionError, match="Outside reviewed"):
        prepare(tmp_path, "late", etf=True)
    assert not any((inbox.parent/"price-windows"/(n + ".json")).exists() for n in ("unknown", "late"))


def test_uncertain_revision_holds_dependent_pool_not_independent_review_or_raw(tmp_path, monkeypatch, source_notice):
    from prajna.data import stock_terms
    from prajna.data.daily_lake import DailyLake

    inbox, prices = setup(tmp_path)
    first = source_notice(inbox)
    other = dict(source_notice(inbox, "Z001", **{"基金主代码": Z}), availability_evidence="e"*64)
    plan(inbox, "combined-original", prices, D, [review(S, D, first), review(Z, D, other)])
    old = prepare(tmp_path, "combined-original", etf=True)
    # Independent Z authorization and its own full reviewed baseline, not a fallback invented from a failed plan.
    plan(inbox, "z-original", prices, D, [review(Z, D, other)], symbols=(Z,))
    z_old = prepare(tmp_path, "z-original", etf=True)
    bad = source_notice(inbox, "S003", correction=True, **{"除息日（场内）": D[4]})
    good = dict(source_notice(inbox, "Z002", correction=True, **{"基金主代码": Z, "原实施公告编号": "Z001"}),
                availability_evidence="f"*64)
    plan(inbox, "combined-corrected", prices, D, [review(S, [D[6]], bad), review(Z, [D[6]], good)],
         "combined-original")
    with pytest.raises(ValueError, match="Unlinked or changed entitlement dates") as blocked:
        prepare(tmp_path, "combined-corrected", etf=True)
    assert str(blocked.value) == (f"Unlinked or changed entitlement dates: symbol={S!r}, "
                                  f"event_id={S + ':IN001'!r}, mismatched=ex_date")
    assert not (inbox.parent/"price-windows/combined-corrected.json").exists()
    # Authorization cannot silently shrink the original combined entitlement base.
    plan(inbox, "wrong-base", prices, D, [review(Z, [D[6]], good)], "combined-original", symbols=(Z,))
    with pytest.raises(PermissionError, match="Incompatible named ETF disclosure base"):
        prepare(tmp_path, "wrong-base", etf=True)
    plan(inbox, "z-corrected", prices, D, [review(Z, [D[6]], good)], "z-original", symbols=(Z,))
    z_new = prepare(tmp_path, "z-corrected", etf=True)
    assert etf_window.reviewed_symbols(tmp_path, z_new) == {Z}
    assert [f["amount"] for f in read(tmp_path, z_new, D[6], Z)] == [2, 3]
    assert [f["amount"] for f in read(tmp_path, z_old, D[2], Z)] == [2]
    objects = stock_terms.folder_path(DailyLake(tmp_path/"PrajnaData", lambda *_: True))
    previous_objects = set(objects.iterdir())
    (inbox/good["path"]).unlink()
    read_packet = stock_terms.read_local_packet_at
    reads = []

    def observed(*args):
        reads.append(args[1])
        return read_packet(*args)

    monkeypatch.setattr(stock_terms, "read_local_packet_at", observed)
    assert maintain(tmp_path, "z-corrected", etf=True, action="update") == z_new["snapshot"]
    assert not reads and set(objects.iterdir()) == previous_objects
    assert [f["amount"] for f in read(tmp_path, old, D[2], S)] == [2]
    assert [f["amount"] for f in read(tmp_path, old, D[2], Z)] == [2]
    # The owner explicitly authorizes a separate raw-price plan. No dividend assumptions are fabricated.
    plan(inbox, "raw-original", prices, D, [], symbols=(S, Z))
    path = inbox / "raw-original.json"
    owner = json.loads(path.read_text())
    del owner["terms"]
    path.write_text(json.dumps(owner))
    raw = prepare(tmp_path, "raw-original", etf=True)
    assert not raw.get("stock_terms")
    price_view = etf_window.read_window(tmp_path, raw, before_read=lambda _: True, days=D[5:])
    assert len(price_view["observations"]) == len((S, Z))*3*len(D[5:])
    assert {o["field"] for o in price_view["observations"]} == {"etf_open", "etf_close", "suspended"}
    assert not price_view["gaps"]


def _selectable_pdf(pages):
    """Typeset fictional pages locally, using only a standard CJK character collection."""
    # Standard CJK character collection and explicit Unicode map, no embedded external font bytes.
    cmap = (b"begincmap /CMapName /Synthetic def /CMapType 2 def 1 begincodespacerange "
            b"<0000> <FFFF> endcodespacerange 1 beginbfrange <0000> <FFFE> <0000> endbfrange endcmap")
    def pdf_stream(data):
        return f"<< /Length {len(data)} >>\nstream\n".encode() + data + b"\nendstream"
    ids = [6 + 2*i for i in range(len(pages))]
    kids = " ".join(f"{n} 0 R" for n in ids)
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode(),
               b"<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light /Encoding /UniGB-UCS2-H "
               b"/DescendantFonts [4 0 R] /ToUnicode 5 0 R >>",
               b"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light /DW 1000 "
               b"/CIDSystemInfo << /Registry (Adobe) /Ordering (GB1) /Supplement 4 >> >>",
               pdf_stream(cmap)]
    for n, blocks in zip(ids, pages, strict=True):
        stream = b"\n".join(f"BT /F 10 Tf 1 0 0 1 {x} {y} Tm <{line.encode('utf-16-be').hex()}> Tj ET".encode()
                            for x, y, line in blocks) if not isinstance(blocks, bytes) else blocks
        objects.extend([f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 800 800] "
                        f"/Resources << /Font << /F 3 0 R >> >> /Contents {n+1} 0 R >>".encode(),
                        pdf_stream(stream)])
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{n} 0 obj\n".encode()+obj+b"\nendobj\n"
    start = len(data)
    data += f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        data += f"{offset:010} 00000 n \n".encode()
    data += f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()
    return bytes(data)


def pdf_notice(folder, ref="IN001", *, correction=False, unit="人民币元/10份", extra=(), omit=(), symbol=S,
               pages=1, blank=False, **replace):
    """A fictional one-page typeset, selectable two-column issuer table. No data/font download or OCR."""
    title = "合成示范交易型开放式指数证券投资基金收益分配" + ("更正" if correction else "") + "公告"
    rows = [("基金主代码", symbol), ("公告编号", ref), *([("原实施公告编号", "IN001")] if correction else []),
            (f"本次分红方案（单位：{unit}）", "3.00" if correction else "2.00"),
            ("权益登记日（场内）", D[2]), ("除息日（场内）", D[3]), ("红利发放日（场内）", D[5]),
            ("红利发放日（场外）", D[4]), *extra]
    rows = [(k, replace.get(k, v)) for k, v in rows]
    blocks = [(36, 752, title)]
    for i, (label, value) in enumerate(rows):
        if label not in omit:
            blocks.extend([(36, 722-22*i, label), (400, 722-22*i, value)])
    data = _selectable_pdf([[] if blank else blocks] * pages)
    path = folder / (ref+".pdf")
    path.write_bytes(data)
    return dict(path=path.name, sha256=sha256(data).hexdigest(), format="listed_etf_dividend_pdf_v1",
                source="synthetic-issuer", available_at=(D[6] if correction else D[1])+"T12:00:00+08:00",
                collected_at=AT, availability_evidence=("b" if correction else "a")*64)



@pytest.fixture(params=["utf8", "pdf"])
def source_notice(request):
    return pdf_notice if request.param == "pdf" else listed_table


@pytest.mark.parametrize(("options", "diagnostic"), [
    ({"blank": True}, "Missing selectable PDF text layer"),
    ({"pages": 2}, "exactly one PDF page"),
    ({"omit": ("红利发放日（场内）",)}, "红利发放日（场内）"),
    ({"红利发放日（场内）": "2025-02-31"}, "Invalid calendar date in issuer field: 红利发放日（场内）"),
    ({"symbol": "161505"}, "share class"),
    ({"unit": "人民币元/100份"}, "unit"),
    ({"extra": (("权益登记日（场内）", D[2]),)}, "权益登记日（场内）"),
])
def test_unsupported_pdf_is_not_evidence(tmp_path, options, diagnostic):
    from prajna.data.etf_disclosure import reviewed_notice
    item = pdf_notice(tmp_path, **options)
    with pytest.raises(ValueError, match=re.escape(diagnostic)):
        reviewed_notice((tmp_path/item["path"]).read_bytes(), item, S)


def test_pdf_per_share_extracts_original_and_missing_tool_holds(tmp_path, monkeypatch):
    from prajna.data import etf_disclosure
    item = pdf_notice(tmp_path, unit="人民币元/份")
    raw = (tmp_path/item["path"]).read_bytes()
    fact = etf_disclosure.reviewed_notice(raw, item, S)
    assert (fact["amount_unit"], fact["amount"]) == ("per_share", 2)
    assert fact["source_sha256"] == sha256(raw).hexdigest()
    monkeypatch.setattr(etf_disclosure.shutil, "which", lambda *a, **kw: None)
    with pytest.raises(ValueError, match="Poppler"):
        etf_disclosure.reviewed_notice(raw, item, S)

def test_joint_market_issuer_sections_are_disambiguated():
    """Fictional facts; the transfer date and off-market column must never substitute for holder payment."""
    from prajna.data import etf_disclosure as parser
    original = """合成示范交易型开放式指数证券投资基金分红公告
公告送出日期：2025年1月3日
1 公告基本信息
基金名称 合成示范交易型开放式指数证券投资基金
基金主代码 510300
基金管理人名称 某某基金管理有限公司
本次分红方案（单位：元/10份基金份额） 2.40
有关年度分红次数的说明 本次分红为2025年度第一次分红。
注：本基金场内及场外份额的收益分配方式均为现金分红。
2 与分红相关的其他信息
权益登记日 2025年1月6日（场内） 2025年1月7日（场外）
除息日 2025年1月7日
现金红利发放日 2025年1月9日（场内） 2025年1月8日（场外）
分红对象 对于场内份额，分红对象为场内份额权益登记日下午上海证券交易
所交易结束后，登记在册的本基金全体场内基金份额持有人。
3 其他需要提示的事项
投资者可在2025年1月9日领取现金红利。
本次收益分配本基金场内基金份额的权益登记日为2025年1月6日，场外基金份额的权益登记日为2025年1月7日。
某某基金管理有限公司
"""
    item = dict(path="demo.pdf", format="listed_etf_sse_cash_table_pdf_v1", sha256="d"*64, source="synthetic",
                available_at=D[1]+"T23:59:59.999999+08:00", collected_at=AT, availability_evidence="a"*64)
    def parse(body, *, symbol=S, extra_pages=(), **changes):
        pages = [[(20, 760 - 20*i, line) for i, line in enumerate(part.splitlines())]
                 for part in (body[:body.index("2 与分红")], body[body.index("2 与分红"):body.index("3 其他")],
                              body[body.index("3 其他"):])]
        raw = _selectable_pdf(pages + list(extra_pages))
        return parser.reviewed_notice(raw, dict(item, **changes), symbol)
    with pytest.raises(ValueError, match="XSHG"):
        parse(original.replace(S, "159999"), symbol="159999")
    # A valid text-layer notice plus a blank/scan-only continuation must not be truncated to a good prefix.
    scan = b"q 700 0 0 700 10 10 cm BI /W 1 /H 1 /CS /G /BPC 8 /F /AHx ID 00> EI Q"
    for extra in ([], scan):
        with pytest.raises(ValueError, match="every"):
            parse(original, extra_pages=[extra])
    # A distinct single-market design: a prior-year distribution ordinal is not the settlement year.
    single = (original.replace("本基金场内及场外份额的收益分配方式均为现金分红", "本基金收益分配采取现金方式")
              .replace("本次分红为2025年度第一次分红。", "2024年第一次分红")
              .replace("（场内） 2025年1月7日（场外）", "").replace("（场内） 2025年1月8日（场外）", "")
              .replace("对于场内份额，分红对象为场内份额权益登记日", "权益登记日")
              .replace("，登记在册的本基金全体场内基金份额持有人", "，在中国证券登记结算有限责任公司上海分公司登记在册的本基金全体基金份额持有人")
              .replace("本次收益分配本基金场内基金份额的权益登记日为2025年1月6日，场外基金份额的权益登记日为2025年1月7日。", ""))
    parsed = parse(single)
    assert parsed["event_id"] == S+":distribution-2024-1" and parsed["pay_date"] == D[5]
    with pytest.raises(ValueError, match="Inconsistent"):
        parse(single.replace("2025年1月9日领取", "2024年1月9日领取"))
    row = parse(original)
    assert (row["amount_unit"], row["amount"], row["record_date"], row["ex_date"], row["pay_date"]) == (
        "per_10_shares", 2.4, D[2], D[3], D[5])
    assert row["event_id"].startswith(S+":") and row["collected_at"] == AT
    for wrong in (original.replace("（场外）", "（场内）"), original.replace("日领取", "日划拨"),
                  original.replace("1月9日领取", "1月8日领取"), original.replace("元/10份", "元/100份"),
                  original.replace("指数证券投资基金分红公告", "指数证券投资基金分红更正公告"),
                  original.replace("本基金场内基金份额的权益登记日为2025年1月6日", "本基金场内基金份额的权益登记日为2025年1月8日"),
                  original.replace("基金主代码 510300", "基金主代码 510300\n基金主代码 510500"),
                  original.replace("除息日 2025年1月7日", "除息日 2025年1月7日\n除息日 不适用")):
        with pytest.raises(ValueError):
            parse(wrong)
    with pytest.raises(ValueError):
        parse(original, available_at=D[2]+"T23:59:00+08:00")
    with pytest.raises(ValueError, match="end-of-day"):
        parse(original, available_at=D[1]+"T09:00:00+08:00")


def test_sse_cash_pdf_requires_complete_bounded_text():
    from prajna.data.etf_disclosure import reviewed_notice
    item = dict(path="test.pdf", format="listed_etf_sse_cash_table_pdf_v1", sha256="a"*64, source="synthetic",
                available_at=D[1]+"T23:59:59.999999+08:00", collected_at=AT, availability_evidence="a"*64)
    with pytest.raises(ValueError, match="page count"):
        reviewed_notice(_selectable_pdf([[(10, 100, "不可截断")]]*7), item, S)
    with pytest.raises(ValueError, match="Unsupported"):
        reviewed_notice(b"%PDF-" + b"x" * (4 << 20), item, S)
