"""Invented sources only. Pin the vendor page, independent report and effective cut."""
import json

import pytest
from test_v2_etf_research_bridge import operator  # noqa: F401
from test_v2_observed_discovery import MACOS

from prajna_core.adapters.sina_fund_income import acquire_income, parse_history, reconcile_history

SYMBOL = "515080"
DAYS = ["2025-03-17", "2025-03-18", "2025-03-19", "2025-03-20", "2025-03-21"]


def page(symbol=SYMBOL, rows=(("2025/3/18", "2025/3/21", "0.2"),), total="0.2"):
    def tr(cols):
        return "<tr>" + "".join(f"<td>{c}</td>" for c in cols) + "</tr>"
    return (f"<h3>例子ETF({symbol})历史分红</h3><table>"
            + tr(["权益登记日", "红利发放日", "每份分红(元)"])
            + "".join(tr(r) for r in rows) + tr(["", "", "合计:" + total]) + "</table>").encode()


def factors(symbol=SYMBOL, values=(("2025-01-01", "1", "0"), ("2025-03-19", "1", "0.2"))):
    return ("var sh" + symbol + "hfq=" + json.dumps({"total": len(values), "data": [
        {"d": day, "s": split, "u": income, "f": "1"} for day, split, income in values]})).encode()


def test_two_scoped_provider_requests_no_prices_or_announcement_time():
    visited = []
    def transport(url, params, referer, *, timeout):
        visited.append(url)
        return factors() if url.endswith(".js") else page()
    captured = acquire_income(SYMBOL, "SSE", transport)
    assert len(visited) == 2
    events = reconcile_history(captured, SYMBOL, "SSE", DAYS[0], DAYS[-1])
    assert events == [{"record_date": DAYS[1], "ex_date": DAYS[2], "pay_date": DAYS[-1], "amount": "0.2"}]
    assert "known_on" not in events[0]


def test_placeholder_unknown_and_truncation_or_wrong_instrument_rejected():
    assert parse_history(page(rows=(), total="0"), SYMBOL) == []
    for raw in [page(symbol="513500"), page(total="0.4"), page(rows=(("--", "--", "--"),))]:
        with pytest.raises(ValueError):
            parse_history(raw, SYMBOL)


def test_split_not_cash_and_mismatch_not_zero():
    result = {"history": page(rows=(), total="0"), "hfq": factors(values=(
        ("2025-01-01", "1", "0"), (DAYS[2], "2", "0")))}
    assert reconcile_history(result, SYMBOL, "SSE", *DAYS[::4]) == []
    result["history"] = page()
    with pytest.raises(ValueError):
        reconcile_history(result, SYMBOL, "SSE", *DAYS[::4])


def specimen(symbol=SYMBOL):
    from hashlib import sha256
    return {"exchange": "SSE", "listed_on": "2024-01-01", "share_class": "listed_etf", "currency": "CNY",
            "reports": [{"start": DAYS[0], "end": DAYS[-1], "published_on": "2025-04-01",
                         "amount_per_unit": "0.2", "symbol": symbol, "source": "https://www.sse.com.cn/synthetic/period.pdf",
                         "document_sha256": sha256(b"synthetic report").hexdigest()}],
            "announcements": [{"published_on": "2025-03-16", "source": "https://www.sse.com.cn/synthetic/dividend.pdf",
                               "symbol": symbol, "record_date": DAYS[1], "ex_date": DAYS[2], "pay_date": DAYS[-1],
                               "amount_per_unit": "0.2", "document_sha256": sha256(b"synthetic notice").hexdigest()}]}


def test_evidence_scope_and_private_ledger_no_early_spend():
    from prajna_core.data.etf_income import DividendLedger
    from prajna_core.data.etf_income_research import compile_asset, select_basket
    capture = {"history": page(), "hfq": factors()}
    result = compile_asset(SYMBOL, *DAYS[::4], "2025-04-02", specimen(), capture)
    assert result["status"] == "events"
    evidence = select_basket({SYMBOL: result}, [SYMBOL], DAYS, "synthetic", "sample")
    for variant in range(3):
        ledger = DividendLedger(evidence, DAYS[0])
        shares = 100 * (variant + 1)
        for day in DAYS[:2]:
            ledger.close(day, {SYMBOL: shares})
        for day in DAYS[2:]:
            pay, state = ledger.close(day, {SYMBOL: 0})
            assert state["receivable"] == (shares * .2 if day < DAYS[-1] else 0)
            assert pay == (shares * .2 if day == DAYS[-1] else 0)
    assert not select_basket({SYMBOL: result}, [SYMBOL, "513500"], DAYS, "synthetic", "sample")["complete"]


def test_zero_is_evidenced_not_inferred_from_empty_provider():
    from prajna_core.data.etf_income_research import compile_asset
    symbol = "561580"
    info = specimen(symbol)
    info["reports"][0]["amount_per_unit"] = "0"
    info["announcements"] = []
    raw = {"history": page(symbol, (), "0"), "hfq": factors(symbol, (("2024-01-01", "1", "0"),))}
    assert compile_asset(symbol, *DAYS[::4], "2025-04-02", info, raw)["status"] == "verified_zero"
    info["reports"] = []
    assert compile_asset(symbol, *DAYS[::4], "2025-04-02", info, raw)["status"] == "incomplete"


@pytest.fixture
def income_packet(tmp_path, tmp_path_factory, operator, isolated_market_roots):  # noqa: F811
    import base64
    from hashlib import sha256

    from test_v2_factor_fixed import record_workspace

    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    data = tmp_path / "PrajnaData"
    data.mkdir(mode=0o700)
    (data / "trusted_store").mkdir(mode=0o700)
    external = tmp_path_factory.mktemp("operator_income") / "packet.json"
    def enc(raw):
        return base64.b64encode(raw).decode()
    raw_docs = [b"synthetic report", b"synthetic notice", b"synthetic correction"]
    documents = {sha256(raw).hexdigest(): enc(raw) for raw in raw_docs}
    item = {**specimen(), "capture": {"history": enc(page()), "hfq": enc(factors())}}
    packet = {"schema": "personal-etf-income-v1", "data_kind": "synthetic", "from": DAYS[0], "through": DAYS[-1],
              "collected_on": "2025-04-02", "assets": {SYMBOL: item}, "documents": documents}

    def publish(*, code=0):
        external.write_text(json.dumps(packet))
        return operator("etf-income", "--packet", external, "--sha256", sha256(external.read_bytes()).hexdigest(),
                        allowed=set(), code=code)

    return packet, item, resolve_workspace(tmp_path), publish, external


def _snapshot_slot(roots, version):
    store = roots.data / "trusted_store" / "etf-income-research"
    slot, = store.glob("*/" + version)
    return slot


def _snapshot_file(roots, version):
    slot = _snapshot_slot(roots, version)
    marker, = slot.glob(".ready-*")
    return slot / (".generation-" + marker.name.removeprefix(".ready-")) / "snapshot.json"


def test_installed_operator_pins_version_and_cannot_cross_scope(income_packet):
    from prajna_core.data.etf_income_intake import load_income
    _, item, roots, publish, _ = income_packet
    first = publish()
    assert first["coverage"][SYMBOL]["status"] == "events" and first["data_kind"] == "synthetic"
    assert first["scope"] == "personal_etf_discovery_income"
    assert first["coverage"][SYMBOL]["source_replay"] == "externally_retained_operator_packet_required"
    key = first["income_version"]
    snapshot = _snapshot_file(roots, key)
    assert snapshot.stat().st_mode & 0o777 == 0o600
    assert not (roots.state_path.parent / "etf-income-research").exists()
    old = load_income(roots, [SYMBOL], DAYS, "synthetic", key)
    assert old["complete"]
    for symbols, dates, kind in [([SYMBOL], DAYS[1:], "synthetic"), ([SYMBOL], DAYS, "real"), (["513500"], DAYS, "synthetic")]:
        with pytest.raises(ValueError):
            load_income(roots, symbols, dates, kind, key)
    item["reports"][0]["amount_per_unit"] = "0"
    revised = publish()
    assert revised["income_version"] != key and revised["coverage"][SYMBOL]["status"] == "incomplete"
    assert load_income(roots, [SYMBOL], DAYS, "synthetic", key) == old


def test_installed_issuer_payment_revision_links_both_versions_at_real_cutoffs(income_packet):
    import base64
    from hashlib import sha256

    from prajna_core.adapters import legacy_v1
    from prajna_core.data.etf_income import DividendLedger
    from prajna_core.data.etf_income_intake import load_income

    packet, item, roots, publish, _ = income_packet
    days = [*DAYS, "2025-03-24"]
    packet["through"] = item["reports"][0]["end"] = days[-1]
    original = item["announcements"][0]
    first = publish()
    old_version = first["income_version"]
    old = load_income(roots, [SYMBOL], days, "synthetic", old_version)

    amended = {**original, "stage": "correction", "published_on": DAYS[2], "pay_date": days[-1],
               "source": "https://www.sse.com.cn/synthetic/correction.pdf",
               "corrects": original["document_sha256"],
               "document_sha256": sha256(b"synthetic correction").hexdigest()}
    item["announcements"].append(amended)
    item["capture"]["history"] = base64.b64encode(page(rows=((DAYS[1], days[-1], "0.2"),))).decode()
    second = publish()
    assert second["income_version"] != old_version
    new = load_income(roots, [SYMBOL], days, "synthetic", second["income_version"])
    assert new["complete"] and new["data_kind"] == "synthetic" and new["scope"] == first["scope"]
    assert [r["stage"] for r in new["notices"]] == ["implementation", "correction"]
    def visible_pay(at):
        return [r["pay_date"] for group in legacy_v1.for_decision(new["notices"], at)
                for r in group["observations"]]
    assert visible_pay(DAYS[2] + "T15:31:00+08:00") == [DAYS[-1]]
    assert sorted(visible_pay(DAYS[3] + "T09:30:00+08:00")) == [DAYS[-1], days[-1]]
    assert {r["implementation_reference"] for r in new["notices"]} == {original["source"]}
    assert new["notices"][-1]["corrects"] == original["document_sha256"]
    expected_cash = {DAYS[-1]: 20}
    for proof in (old, new):
        ledger = DividendLedger(proof, days[0])
        paid = {}
        for day in days:
            amount, state = ledger.close(day, {SYMBOL: 100})
            if amount:
                paid[day] = amount
        assert paid == expected_cash
        assert state["receivable"] == 0
        expected_cash = {days[-1]: 20}

    assert load_income(roots, [SYMBOL], days, "synthetic", old_version) == old
    amended["corrects"] = "d" * 64
    broken = publish()
    assert broken["coverage"][SYMBOL]["reasons"] == ["unreconciled_announcement_revision"]
    amended.update(corrects=original["document_sha256"], published_on=DAYS[-1])
    assert publish()["coverage"][SYMBOL]["reasons"] == ["payment_date_revision_pending"]


def test_installed_irrelevant_or_after_cut_notices_do_not_change_earlier_facts(income_packet):
    import base64
    from hashlib import sha256

    from prajna_core.data.etf_income_intake import load_income

    packet, item, roots, publish, _ = income_packet
    original = item["announcements"][0]
    first = publish()
    expected = load_income(roots, [SYMBOL], DAYS, "synthetic", first["income_version"])["notices"]
    item["announcements"] += [
        {**original, "source": "https://www.sse.com.cn/synthetic/mirror.pdf"},
        # This separate disclosure is both outside the interval and unusable
        # (no source bytes, invalid amendment). It must not touch old terms.
        {**original, "stage": "correction", "published_on": "2025-04-01", "record_date": "2025-04-04",
         "ex_date": "2025-04-05", "pay_date": "2025-04-08", "corrects": "f" * 64,
         "document_sha256": "c" * 64},
        # Linked, late change cannot reinterpret earlier ex or settlement.
        {**original, "stage": "correction", "published_on": "2025-03-25", "amount_per_unit": "0.3",
         "source": "https://www.sse.com.cn/synthetic/correction.pdf", "corrects": original["document_sha256"],
         "document_sha256": sha256(b"synthetic correction").hexdigest()},
    ]
    newer = publish()
    assert newer["coverage"][SYMBOL]["status"] == "events"
    assert load_income(roots, [SYMBOL], DAYS, "synthetic", newer["income_version"])["notices"] == expected

    # Once the vendor bytes no longer support the old economics, do not use
    # the late correction as an early fact, even when the latest period now agrees.
    item["capture"]["history"] = base64.b64encode(page(rows=((DAYS[1], DAYS[-1], "0.3"),), total="0.3")).decode()
    item["capture"]["hfq"] = base64.b64encode(factors(values=(("2025-01-01", "1", "0"), (DAYS[2], "1", "0.3")))).decode()
    item["reports"][0]["amount_per_unit"] = "0.3"
    assert publish()["coverage"][SYMBOL]["reasons"] == ["historical_source_version_not_reproducible"]
    assert load_income(roots, [SYMBOL], DAYS, "synthetic", first["income_version"])["notices"] == expected


def test_same_terms_different_document_is_not_a_mirror(income_packet):
    from hashlib import sha256

    _, item, _, publish, _ = income_packet
    row = item["announcements"][0]
    item["announcements"].append({**row, "source": "https://www.sse.com.cn/synthetic/another.pdf",
                                  "document_sha256": sha256(b"synthetic correction").hexdigest()})
    assert publish()["coverage"][SYMBOL]["reasons"] == ["unreconciled_announcement_revision"]


def test_two_installed_preparers_never_replace_an_existing_inode(income_packet, operator):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor
    from hashlib import sha256

    packet, _, roots, _, external = income_packet
    external.write_text(json.dumps(packet))
    args = ("etf-income", "--packet", external, "--sha256", sha256(external.read_bytes()).hexdigest())
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(operator, *args, allowed=set()) for _ in range(2)]
    left, right = [future.result() for future in futures]
    assert left == right
    path = _snapshot_file(roots, left["income_version"])
    before = path.stat()
    operator(*args, allowed=set())
    assert path.stat().st_ino == before.st_ino and path.stat().st_mtime_ns == before.st_mtime_ns
    slot = _snapshot_slot(roots, left["income_version"])
    assert len(list(slot.glob(".generation-*"))) == 1 and path.stat().st_nlink == 1
    # Existing damaged bytes at the same ID are reported, never overwritten.
    path.write_text("{}")
    operator(*args, allowed=set(), code=2)
    assert path.stat().st_ino == before.st_ino and path.read_text() == "{}"



def test_installed_interrupted_publish_stays_invisible_and_can_resume(income_packet):
    import os
    import subprocess
    import sys
    from hashlib import sha256
    from pathlib import Path

    from prajna_core.data.etf_income_intake import load_income

    packet, _, roots, publish, external = income_packet
    external.write_text(json.dumps(packet))
    key = sha256(external.read_bytes()).hexdigest()
    entry = Path(sys.executable).with_name("prajna-data")
    startup = roots.root / "sitecustomize.py"
    original = startup.read_text()
    try:
        startup.write_text(original + """
_mkdir = os.mkdir
def interrupt_ready(path, *args, **kwargs):
    if isinstance(path, str) and path.startswith(".ready-"):
        os._exit(90)
    return _mkdir(path, *args, **kwargs)
os.mkdir = interrupt_ready
""")
        env = dict(os.environ, PYTHONPATH=str(roots.root), PYTHONDONTWRITEBYTECODE="1")
        run = subprocess.run([entry, "etf-income", "--workspace", roots.root, "--packet", external, "--sha256", key],
                             cwd=roots.root, env=env, capture_output=True, text=True, timeout=20)
    finally:
        startup.write_text(original)
    assert run.returncode == 90 and not run.stdout
    store = roots.data / "trusted_store" / "etf-income-research"
    slot, = [path for path in store.glob("*/*") if path.is_dir()]
    incomplete, = slot.glob(".generation-*")
    assert not list(slot.glob(".ready-*"))
    raw = incomplete / "snapshot.json"
    prior = raw.read_bytes()
    assert raw.stat().st_nlink == 1
    with pytest.raises(ValueError, match="not complete"):
        load_income(roots, [SYMBOL], DAYS, "synthetic", slot.name)

    retried = publish()
    assert retried["income_version"] == slot.name and raw.read_bytes() == prior
    assert load_income(roots, [SYMBOL], DAYS, "synthetic", slot.name)["complete"]
    assert _snapshot_file(roots, slot.name).stat().st_nlink == 1
    assert len(list(slot.glob(".ready-*"))) == 1
    assert len(list(slot.glob(".generation-*"))) == 2


def test_failed_parent_sync_is_not_reported_and_retry_repeats_barriers(income_packet, capsys, monkeypatch):
    import os
    from hashlib import sha256

    from prajna_core.data.cli import main

    packet, _, roots, _, external = income_packet
    external.write_text(json.dumps(packet))
    args = ["etf-income", "--workspace", str(roots.root), "--packet", str(external),
            "--sha256", sha256(external.read_bytes()).hexdigest()]
    real_sync = os.fsync
    stopped = roots.data / "trusted_store"
    check = [roots.data.stat().st_ino, stopped.stat().st_ino]
    trace = []

    def interrupt_once(fd):
        inode = os.fstat(fd).st_ino
        trace.append(inode)
        if inode == check[-1]:
            raise OSError("simulated parent sync failure")
        real_sync(fd)

    monkeypatch.setattr(os, "fsync", interrupt_once)
    assert main(args) == 2 and json.loads(capsys.readouterr().out)["status"] == "error"
    assert trace == check
    store = stopped / "etf-income-research"
    assert not list(store.iterdir())

    trace.clear()
    def observe(fd):
        trace.append(os.fstat(fd).st_ino)
        real_sync(fd)
    monkeypatch.setattr(os, "fsync", observe)
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "recorded"
    slot = _snapshot_slot(roots, result["income_version"])
    assert trace[:3] == [*check, store.stat().st_ino]
    assert slot.parent.stat().st_ino in trace and slot.stat().st_ino in trace


def test_final_sync_failure_blocks_reader_until_barrier_then_retries_without_replacement(
    income_packet, capsys, monkeypatch,
):
    import os
    import stat
    from hashlib import sha256

    from prajna_core.data.cli import main
    from prajna_core.data.etf_income_intake import load_income

    packet, item, roots, publish, external = income_packet
    old_version = publish()["income_version"]
    old = _snapshot_file(roots, old_version)
    original = old.read_bytes()
    item["reports"][0]["source"] = "https://www.sse.com.cn/synthetic/period-mirror.pdf"
    external.write_text(json.dumps(packet))
    args = ["etf-income", "--workspace", str(roots.root), "--packet", str(external),
            "--sha256", sha256(external.read_bytes()).hexdigest()]
    real_sync = os.fsync
    failed = set()
    def transient_failure(fd):
        info = os.fstat(fd)
        if (not failed and stat.S_ISDIR(info.st_mode)
                and any(name.startswith(".ready-") for name in os.listdir(fd))):
            failed.add(info.st_ino)
        if info.st_ino in failed:
            raise OSError("simulated publication-directory fsync failure")
        real_sync(fd)
    monkeypatch.setattr(os, "fsync", transient_failure)
    assert main(args) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "error"
    store = roots.data / "trusted_store" / "etf-income-research"
    slot, = [path for path in store.glob("*/*") if path.stat().st_ino in failed]
    pending = _snapshot_file(roots, slot.name)
    before = pending.stat()
    with pytest.raises(ValueError, match="readiness could not be synchronized"):
        load_income(roots, [SYMBOL], DAYS, "synthetic", slot.name)
    assert load_income(roots, [SYMBOL], DAYS, "synthetic", old_version)["complete"]

    # After the failure clears a reader can finish the exact barrier; writer
    # retry also recovers this same witness without rewriting either version.
    monkeypatch.setattr(os, "fsync", real_sync)
    assert load_income(roots, [SYMBOL], DAYS, "synthetic", slot.name)["complete"]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["income_version"] == slot.name
    assert pending.stat().st_ino == before.st_ino and pending.stat().st_mtime_ns == before.st_mtime_ns
    assert len(list(slot.glob(".ready-*"))) == 1 and old.read_bytes() == original


def test_installed_record_equals_ex_is_not_full_income(income_packet):
    import base64

    _, item, _, publish, _ = income_packet
    item["announcements"][0]["ex_date"] = DAYS[1]
    item["capture"]["hfq"] = base64.b64encode(factors(values=(
        ("2025-01-01", "1", "0"), (DAYS[1], "1", "0.2")))).decode()
    assert publish()["coverage"][SYMBOL]["reasons"] == ["invalid_issuer_entitlement_terms"]
    item["announcements"] = []
    assert publish()["coverage"][SYMBOL]["reasons"] == ["same_origin_distribution_conflict"]


def test_installed_income_path_rejects_untrusted_store(income_packet):
    _, _, roots, publish, _ = income_packet
    private = roots.data / "trusted_store"
    private.chmod(0o755)
    result = publish(code=2)
    assert result["status"] == "error" and result["stage"] == "etf-income"
    assert not (private / "etf-income-research").exists()


def test_online_hashes_are_not_replayable_and_raw_source_not_retained(income_packet, monkeypatch):
    import argparse
    from datetime import datetime
    from hashlib import sha256
    from zoneinfo import ZoneInfo

    from prajna_core.data import etf_income_intake

    packet, item, roots, _, external = income_packet
    packet.update(data_kind="real", permission="personal_local_distribution_research",
                  collected_on=datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat())
    item.pop("capture")
    external.write_text(json.dumps(packet))
    monkeypatch.setattr(etf_income_intake, "acquire_income", lambda *args: {"history": page(), "hfq": factors()})
    monkeypatch.setattr(etf_income_intake.legacy_v1, "provider_test_url", lambda: None)
    args = argparse.Namespace(packet=external, sha256=sha256(external.read_bytes()).hexdigest(), fetch_sina=True)
    result = etf_income_intake.prepare(roots, args)
    assert result["coverage"][SYMBOL] == {"status": "incomplete", "source_replay": "not_available",
                                          "reasons": ["online_originals_not_retained"]}
    snapshot = _snapshot_file(roots, result["income_version"])
    data = json.loads(snapshot.read_bytes())["assets"][SYMBOL]
    assert data["source_hashes"]["history"] == sha256(page()).hexdigest()
    assert data["notices"] == [] and "例子".encode() not in snapshot.read_bytes()
    args.fetch_sina = False
    with pytest.raises(ValueError, match="personal-use permission"):
        etf_income_intake.prepare(roots, args)




@pytest.mark.parametrize("symbol", ["510360", "513500", "511010", "518880", "561580"])
def test_private_window_zero_must_not_extend_back_or_forward(symbol):
    from prajna_core.data.etf_income_research import compile_asset
    item = specimen(symbol)
    item["reports"][0]["amount_per_unit"] = "0"
    item["announcements"] = []
    split = "2" if symbol == "513500" else "1"
    data = {"history": page(symbol, ((DAYS[2], "1970/1/1", ""),) if symbol == "513500" else (), "0"),
            "hfq": factors(symbol, (
        ("2024-01-01", "1", "0"), (DAYS[2], split, "0")))}
    assert compile_asset(symbol, *DAYS[::4], "2025-04-02", item, data)["status"] == "verified_zero"
    assert compile_asset(symbol, "2025-03-14", DAYS[-1], "2025-04-02", item, data)["status"] == "incomplete"
    assert compile_asset(symbol, DAYS[0], "2025-03-24", "2025-04-02", item, data)["status"] == "incomplete"


def test_zero_tail_join_verifies_prefix_without_extending_existing_coverage(monkeypatch):
    from prajna_core.data import etf_income_research

    first, seam, last = "2025-03-14", DAYS[0], DAYS[-1]
    coverage = {"from": seam, "through": last, "source": "synthetic reviewed-coverage control"}
    def reviewed(symbols, days):
        return {"coverage": coverage, "uncovered_symbols": [] if days[0] == seam else symbols,
                "notices": [], "evidence_id": "synthetic-tested-tail"}
    monkeypatch.setattr(etf_income_research, "reviewed_income", reviewed)
    item = specimen()
    item["reports"][0].update(start=first, end="2025-03-16", published_on=seam, amount_per_unit="0")
    item["announcements"] = []
    result = etf_income_research.compile_asset(SYMBOL, first, last, "2025-04-02", item,
                                               {"history": page(rows=(), total="0"),
                                                "hfq": factors(values=(("2024-01-01", "1", "0"),))},
                                               reuse_reviewed_zero=True)
    assert result["status"] == "verified_zero"
    assert result["reviewed_zero_segment"]["from"] == seam
    assert result["separately_checked_through"] == "2025-03-16" and coverage["from"] == seam
    with pytest.raises(ValueError, match="reviewed_zero_seam_conflict"):
        etf_income_research._reviewed_zero_tail(SYMBOL, first, last, [{"pay_date": seam}])


def test_pending_future_ex_and_late_revision_are_not_income():
    from prajna_core.data.etf_income_research import compile_asset
    info = specimen()
    cap = {"history": page(), "hfq": factors()}
    info["announcements"][0]["published_on"] = DAYS[3]
    assert compile_asset(SYMBOL, *DAYS[::4], "2025-04-02", info, cap)["reasons"] == ["terms_not_known_before_record"]
    info = specimen()
    info["announcements"][0].update(record_date=DAYS[-1], ex_date="2025-03-24", pay_date="2025-03-25")
    info["reports"][0]["amount_per_unit"] = "0"
    cap = {"history": page(rows=((DAYS[-1], "2025-03-25", "0.2"),)), "hfq": factors(values=(("2024-01-01", "1", "0"),))}
    result = compile_asset(SYMBOL, *DAYS[::4], "2025-04-02", info, cap)
    assert result["status"] == "verified_zero" and not result["notices"]


@pytest.mark.usefixtures("isolated_market_roots")
def test_installed_discovery_price_reviewed_and_research_are_distinct(tmp_path, tmp_path_factory, capsys,
                                                                      operator):  # noqa: F811
    import base64
    from hashlib import sha256

    from cli_helpers import data_report
    from test_v2_native_threshold import bind
    request, cycle, _ = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a))
    def preview(*extra, code=0):
        return operator("etf", "preview", "--name", cycle["name"], "--research-grant", request[-1],
                        "--warmup", "2", "--strategy", "example", "--template", "permanent", *extra,
                        program="prajna-discovery", allowed=set(), code=code)
    default = preview()
    reviewed = preview("--dividends", "reviewed")
    proposed = preview("--dividends", "research")
    assert len({r["preview_id"] for r in (default, reviewed, proposed)}) == 3
    assert "dividend_evidence" not in default
    assert "tier" not in reviewed["dividend_evidence"]
    assert proposed["dividend_evidence"]["tier"] == "personal_research_only"
    assert sorted(proposed["dividend_evidence"]["uncovered_symbols"]) == sorted(proposed["symbols"])
    assert "price_return_only" in proposed["limitations"]
    assert "only valid" in preview("--dividends", "reviewed", "--income-version", "b" * 64, code=2)["error"]

    # Bind a real *product* CLI evidence version to the exact synthetic
    # Development selection. The audit fixture forbids opening market payloads.
    assets = {}
    first, last = default["warmup"][0], default["development"][-1]
    for symbol in default["symbols"]:
        item = specimen(symbol)
        item["listed_on"] = first
        item["exchange"] = "SZSE" if symbol.startswith("1") else "SSE"
        item["announcements"] = []
        item["reports"][0].update(start=first, end=last, published_on=last, amount_per_unit="0")
        src = factors(symbol, ((first, "1", "0"),))
        if item["exchange"] == "SZSE":
            src = src.replace(b"var sh", b"var sz", 1)
        item["capture"] = {"history": base64.b64encode(page(symbol, (), "0")).decode(),
                           "hfq": base64.b64encode(src).decode()}
        assets[symbol] = item
    market = tmp_path / "PrajnaData"
    (market / "trusted_store").mkdir(mode=0o700, exist_ok=True)
    raw = b"synthetic report"
    packet = {"schema": "personal-etf-income-v1", "data_kind": "synthetic", "from": first, "through": last,
              "collected_on": last, "assets": assets,
              "documents": {sha256(raw).hexdigest(): base64.b64encode(raw).decode()}}
    external = tmp_path_factory.mktemp("preview_income") / "packet.json"
    external.write_text(json.dumps(packet))
    saved = operator("etf-income", "--packet", external, "--sha256", sha256(external.read_bytes()).hexdigest(),
                     allowed=set())
    loaded = preview("--dividends", "research", "--income-version", saved["income_version"])
    assert loaded["dividend_evidence"]["version"] == saved["income_version"]
    assert loaded["dividend_evidence"]["complete"]
    assert "price_return_only" not in loaded["limitations"]
    assert {r["status"] for r in loaded["dividend_evidence"]["coverage"].values()} == {"verified_zero"}


@pytest.mark.isolation
@MACOS
def test_candidate_and_both_controls_receive_one_distribution_at_raw_prices():
    from test_v2_etf_portfolio import execute, projection

    from prajna_core.data.etf_income_research import compile_asset, select_basket
    from prajna_core.registry.portfolio import preview_portfolio_package
    days = ["2025-03-14", *DAYS, "2025-03-24"]
    item = specimen()
    item["reports"][0].update(start=days[0], end=days[-1])
    asset = compile_asset(SYMBOL, days[0], days[-1], "2025-04-02", item, {"history": page(), "hfq": factors()})
    evidence = select_basket({SYMBOL: asset}, [SYMBOL], days, "synthetic", "example")
    assert evidence["complete"]
    data = projection((SYMBOL,), days, warmup=1)
    data["dividend_evidence"] = evidence
    for cell in data["observations"]:
        if cell["session"] >= DAYS[2] and cell["field"] != "suspended":
            cell["value"] = "9.8"
    package = preview_portfolio_package("income", [SYMBOL], parameters={"weights": {SYMBOL: 1, "CASH": 0}})
    output = execute(data, package, research_income=evidence)
    assert output["execution_policy"]["dividend_evidence_tier"] == "personal_research_only"
    for account in (output["candidate"], output["benchmark"], output["buy_hold"]):
        assert account["scope"] == evidence["scope"] and account["data_kind"] == "synthetic"
        points = {p["date"]: p for p in account["equity_curve"]}
        assert points[DAYS[1]]["shares"][SYMBOL] == 4000
        assert points[DAYS[2]]["dividends"]["receivable"] == pytest.approx(800)
        assert points[DAYS[-1]]["cash"] == pytest.approx(800)
        assert points[DAYS[-1]]["dividends"]["receivable"] == 0
        assert points[DAYS[-1]]["nav"] == pytest.approx(40000)
        assert account["metrics"]["total_return"] == pytest.approx(0)
