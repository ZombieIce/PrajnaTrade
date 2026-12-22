"""Synthetic ETF-only operator publication through the production Minimal adapter."""

import json
from hashlib import sha256

import pytest
from cli_helpers import assert_hex, data_report, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
FUNDS = ("511260", "513300", "518880")
FIRST, LAST = "2024-04-29", "2024-04-30"
GRANT = ("--archive-reference", "fixture-v1")
SCOPE = ("--start", FIRST, "--end", LAST, "--expect-data-kind", "synthetic", *GRANT, "--etf-symbols", *FUNDS)


def acquire(root, capsys, start, end, symbols=FUNDS, change=None):
    packet = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())
    packet["calendar"]["rows"] = [r for r in packet["calendar"]["rows"] if start <= r[0] <= end]
    for name in ("directory", "bars"):
        packet[name] = {code: table for code, table in packet[name].items() if code[3:] in symbols}
    for table in packet["bars"].values():
        table["rows"] = [r for r in table["rows"] if start <= r[0] <= end]
    if change:
        change(packet)
    path = root / "invented.json"
    path.write_text(json.dumps(packet))
    args = ("minimal-etf", "--start", start, "--end", end,
            *(a for s in symbols for a in ("--symbol", s)), "--synthetic-sha256", sha256(path.read_bytes()).hexdigest())
    preview = data_report(root, capsys, *args, "--preview")
    assert preview["plan"]["upstream"] == "exact_etfs"
    approved = (*args, *GRANT, "--confirm-private-archive", preview["plan_id"])
    first = data_report(root, capsys, *approved, "--execute", "--synthetic-sdk", path)
    path.unlink()
    hit = data_report(root, capsys, *approved, "--offline")
    assert first["requests"] == hit["requests"] == 0 and not first["reused"] and hit["reused"]
    assert first["version_id"] == hit["version_id"]
    return first["version_id"]


def publish(root, capsys, *versions):
    args = ("init-packs", "--publish-etf", *versions, *SCOPE)
    plan = data_report(root, capsys, *args, "--preview")
    assert plan["status"] == "planned" and plan["requests"] == 0
    return data_report(root, capsys, *args, "--execute", "--confirm-private-archive", plan["plan_id"])


def test_minimal_prices_to_one_fixed_cross_shard_consumer(tmp_path, capsys, monkeypatch):
    from prajna_core.data import acquisition

    monkeypatch.setattr(acquisition, "collect_sdk", lambda *a, **kw: pytest.fail("Unexpected worker"))
    a = acquire(tmp_path, capsys, FIRST, FIRST)
    b = acquire(tmp_path, capsys, LAST, LAST)
    report = publish(tmp_path, capsys, b, a)
    handoff = report["etf_handoff_version"]
    assert_hex(handoff)
    assert report["requests"] == 0 and not report["decision_ready"] and not report["formal_validation_eligible"]
    assert report["data_kind"] == "synthetic" and report["gaps"] == []
    plan = report["plan"]
    assert plan["etf_symbols"] == list(FUNDS) and plan["interval"] == {"start": FIRST, "end": LAST}
    assert [s["version_id"] for s in report["shards"]] == [a, b]
    for shard in report["shards"]:
        assert shard["clock_basis"] == "actual_receipt_only" and shard["last_evidence_at"]["close"]
        assert shard["units"]["etf_volume"] == "units" and shard["units"]["etf_amount"] == "CNY"
        assert shard["price_basis"] == "unadjusted" and set(shard["securities"]) == set(FUNDS)
    assert publish(tmp_path, capsys, a, b) == report
    assert data_report(tmp_path, capsys, "init-packs", "--etf-handoff-version", handoff, *SCOPE, "--offline") == report
    from prajna_core.data.etf_handoff import read_etf_handoff
    from prajna_core.workspace.roots import resolve_workspace

    assert read_etf_handoff(resolve_workspace(tmp_path), handoff, symbols=FUNDS, start=FIRST, end=LAST,
                            archive_reference="fixture-v1", expected_data_kind="synthetic") == report


def test_holes_and_overlapping_or_incompatible_shards_cannot_publish(tmp_path, capsys):
    first = acquire(tmp_path, capsys, FIRST, FIRST)
    args = ("init-packs", "--publish-etf", first)
    partial = data_report(tmp_path, capsys, *args, *SCOPE, "--preview", code=3)
    assert "etf_handoff_version" not in partial and "plan_id" not in partial
    assert partial["gaps"] == [{"code": "uncovered_interval", "symbol": s, "start": LAST, "end": LAST} for s in FUNDS]
    full = acquire(tmp_path, capsys, FIRST, LAST)
    data_report(tmp_path, capsys, *args, full, *SCOPE, "--preview", code=2)
    data_report(tmp_path, capsys, *args, first, *SCOPE, "--preview", code=2)

    def relisted(packet):
        packet["directory"]["sh.511260"]["rows"][0][2] = "2020-03-05"

    second = acquire(tmp_path, capsys, LAST, LAST, change=relisted)
    bad = data_report(tmp_path, capsys, *args, second, *SCOPE, "--preview", code=2)
    assert "identity" in bad["error"]


def test_disjoint_members_need_one_calendar_and_disclose_missing_vs_halts(tmp_path, capsys):
    left = acquire(tmp_path, capsys, FIRST, LAST, FUNDS[:1])
    right = acquire(tmp_path, capsys, FIRST, LAST, FUNDS[1:])
    assert len(publish(tmp_path, capsys, left, right)["shards"]) == 2

    def closed(packet):
        packet["calendar"]["rows"][0][1] = "0"
        for table in packet["bars"].values():
            table["rows"].pop(0)

    other = acquire(tmp_path, capsys, FIRST, LAST, FUNDS[1:], closed)
    bad = data_report(tmp_path, capsys, "init-packs", "--publish-etf", left, other, *SCOPE, "--preview", code=2)
    assert "calendar" in bad["error"]

    def incomplete(packet):
        packet["bars"]["sh.511260"]["rows"].pop(0)
        packet["bars"]["sh.513300"]["rows"][0][7:9] = ["0", "0"]
        packet["bars"]["sh.518880"]["rows"][0][2:] = ["", "", "", "", "9", "0", "0", "3", "0"]

    price = acquire(tmp_path, capsys, FIRST, LAST, change=incomplete)
    partial = data_report(tmp_path, capsys, "init-packs", "--publish-etf", price, *SCOPE, "--preview", code=3)
    assert "etf_handoff_version" not in partial
    funds = partial["shards"][0]["securities"]
    assert funds["511260"]["missing_dates"] == [FIRST]
    assert funds["513300"]["zero_volume_dates"] == [FIRST] and not funds["513300"]["missing_dates"]
    assert funds["518880"]["suspended_dates"] == [FIRST] and not funds["518880"]["zero_volume_dates"]


def test_wrong_scope_kind_grant_and_local_lookalike_never_open_payload(tmp_path, capsys, monkeypatch):
    from prajna_core.data import acquisition, capture_validation, market_versions

    a = acquire(tmp_path, capsys, FIRST, FIRST)
    b = acquire(tmp_path, capsys, LAST, LAST)
    result = publish(tmp_path, capsys, a, b)
    replay = ("init-packs", "--etf-handoff-version", result["etf_handoff_version"], "--offline")
    sample = repo_root() / "examples/minimal-etf-synthetic.json"
    local = data_report(tmp_path, capsys, "import-daily", "--file", sample,
                        "--sha256", sha256(sample.read_bytes()).hexdigest())
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]

    def denied(*_args, **_kwargs):
        pytest.fail("Out-of-scope grant reached a market payload")

    with monkeypatch.context() as patch:
        patch.setattr(market_versions, "_verify_payload", denied)
        patch.setattr(acquisition, "archived_pack", denied)
        patch.setattr(capture_validation, "archived_pack", denied)
        for scope in (SCOPE[:-1], SCOPE[:3] + (FIRST,) + SCOPE[4:],
                      SCOPE[:5] + ("real",) + SCOPE[6:], SCOPE[:6] + SCOPE[8:],
                      SCOPE[:7] + ("QuArAnTiNeD",) + SCOPE[8:]):
            data_report(tmp_path, capsys, *replay, *scope, code=2)
            data_report(tmp_path, capsys, "init-packs", "--publish-etf", a, b, *scope, "--preview", code=2)
        data_report(tmp_path, capsys, "init-packs", "--publish-etf", a, local["version_id"], *SCOPE, "--preview", code=2)
        data_report(tmp_path, capsys, "init-packs", "--publish-etf", a, b, *SCOPE, "--execute",
                    "--confirm-private-archive", "0" * 64, code=2)
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before
    assert data_report(tmp_path, capsys, *replay, *SCOPE) == result


def test_corrupt_frozen_evidence_never_switches_version_or_repairs_itself(tmp_path, capsys):
    a = acquire(tmp_path, capsys, FIRST, LAST)
    old = publish(tmp_path, capsys, a)
    replay = ("init-packs", "--etf-handoff-version", old["etf_handoff_version"], *SCOPE, "--offline")
    b = acquire(tmp_path, capsys, FIRST, FIRST)
    c = acquire(tmp_path, capsys, LAST, LAST)
    newer = publish(tmp_path, capsys, b, c)
    assert newer["etf_handoff_version"] != old["etf_handoff_version"]
    assert data_report(tmp_path, capsys, *replay) == old
    backup = tmp_path / "copy"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", backup)
    meta = data_report(tmp_path, capsys, "version", "--version", a)
    lake = tmp_path / "PrajnaData" / "market_data"
    for group, key in (("daily_sources", meta["acquisition"]["capture_sha256"]),
                       ("daily_versions", a), ("pack_receipts", old["etf_handoff_version"])):
        item = lake / group / key[:2] / key
        saved = item.read_bytes()
        item.write_bytes(b"damage")
        assert str(tmp_path) not in str(data_report(tmp_path, capsys, *replay, code=2))
        assert item.read_bytes() == b"damage"
        item.unlink()
        assert str(tmp_path) not in str(data_report(tmp_path, capsys, *replay, code=2))
        assert not item.exists()
        assert data_report(tmp_path, capsys, *replay, "--data-root", backup) == old
        item.write_bytes(saved)
    assert data_report(tmp_path, capsys, *replay) == old


def test_rehashed_misbound_partition_is_not_the_normalized_sdk_capture(tmp_path, capsys):
    from prajna_core.contracts.schema import canonical_json

    price = acquire(tmp_path, capsys, FIRST, LAST)
    lake = tmp_path / "PrajnaData" / "market_data"
    version = lake / "daily_versions" / price[:2] / price
    meta = json.loads(version.read_bytes())
    request = meta["acquisition"]["request_id"]
    # A different, independently valid partition must not authenticate this provider capture.
    def changed(packet):
        packet["bars"]["sh.511260"]["rows"][0][7:9] = ["0", "0"]

    other = acquire(tmp_path, capsys, FIRST, LAST, change=changed)
    replacement = json.loads((lake / "daily_versions" / other[:2] / other).read_bytes())
    part = next(item for item in meta["partitions"] if item["table"] == "daily")
    part.update(next(item for item in replacement["partitions"] if item["table"] == "daily"))
    raw = canonical_json(meta).encode("ascii")
    fake = sha256(raw).hexdigest()
    target = lake / "daily_versions" / fake[:2] / fake
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(raw)
    for group in ("daily_acquisitions", "daily_acquisition_commits"):
        (lake / group / request[:2] / request).write_text(fake)
    result = data_report(tmp_path, capsys, "init-packs", "--publish-etf", fake, *SCOPE, "--preview", code=2)
    assert "etf_handoff_version" not in result


def test_rejects_private_path_errors_and_unrelated_modes(tmp_path, capsys):
    price = acquire(tmp_path, capsys, FIRST, LAST)
    for flags in (("--profile", "standard"), ("--market", "cn_main_board"), ("--collector-port", "1234"),
                  ("--etf-price-versions", price), ("--share-event-versions", price), ("--query-budget", "3")):
        data_report(tmp_path, capsys, "init-packs", "--publish-etf", price, *SCOPE, "--preview", *flags, code=2)
    invalid = data_report(tmp_path, capsys, "init-packs", "--publish-etf", price, *SCOPE, "--preview",
                          "--data-root", tmp_path / "PrajnaStrategies", code=2)
    assert str(tmp_path) not in invalid["error"]


def _replace_pin(lake, old, meta, receipt):
    from prajna_core.contracts.schema import canonical_json, digest

    def write(group, value):
        key = digest(value)
        target = lake / group / key[:2] / key
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(canonical_json(value).encode("ascii"))
        return key

    pin = write("daily_versions", meta)
    request = meta["acquisition"]["request_id"]
    for group in ("daily_acquisitions", "daily_acquisition_commits"):
        (lake / group / request[:2] / request).write_text(pin)
    altered = json.loads(json.dumps(receipt).replace(old, pin))
    altered.pop("etf_handoff_version")
    altered["plan"]["versions"].sort()
    approval = altered["plan_id"] = digest(altered["plan"])
    return pin, approval, write("pack_receipts", altered)


@pytest.mark.parametrize("fault", ["extra", "missing", "swap_capture", "wrong_package", "size", "revision", "clock"])
def test_all_headers_precede_any_source_and_only_verified_capture_can_select_package(
    tmp_path, capsys, monkeypatch, fault,
):
    from pathlib import Path

    first = acquire(tmp_path, capsys, FIRST, FIRST)
    last = acquire(tmp_path, capsys, LAST, LAST)
    unused = acquire(tmp_path, capsys, FIRST, LAST)
    receipt = publish(tmp_path, capsys, first, last)
    lake = tmp_path / "PrajnaData" / "market_data"
    foreign = data_report(tmp_path, capsys, "version", "--version", unused)["acquisition"]["capture_sha256"]
    meta = json.loads((lake / "daily_versions" / last[:2] / last).read_bytes())
    acquisition = meta["acquisition"]
    capture = acquisition["capture_sha256"]
    if fault == "extra":
        meta["source_sha256s"].append(foreign)
    elif fault == "missing":
        del meta["source_sha256s"]
    elif fault == "swap_capture":
        acquisition["capture_sha256"] = foreign
        meta["source_sha256s"] = sorted([foreign, meta["package_sha256"]])
    elif fault == "wrong_package":
        meta["package_sha256"] = foreign
        meta["source_sha256s"] = sorted([capture, foreign])
    elif fault == "size":
        acquisition["capture_bytes"] = float(acquisition["capture_bytes"])
    elif fault == "revision":
        meta["parent_version"] = unused
    else:
        meta["partitions"][0]["clock_id"] = foreign
    fake, approval, replay = _replace_pin(lake, last, meta, receipt)
    args = ("init-packs", "--publish-etf", first, fake, *SCOPE)
    opened = []
    original = Path.open

    def observe(path, *pos, **kw):
        if path.parent.parent.name in ("daily_sources", "daily_parquet", "daily_clocks"):
            opened.append(path.name)
        return original(path, *pos, **kw)

    allowed = {capture, data_report(tmp_path, capsys, "version", "--version", first)["acquisition"]["capture_sha256"]}
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", observe)
        for command in ((*args, "--preview"), (*args, "--execute", "--confirm-private-archive", approval),
                        ("init-packs", "--etf-handoff-version", replay, *SCOPE, "--offline")):
            data_report(tmp_path, capsys, *command, code=2)
            assert set(opened) <= (allowed if fault == "wrong_package" else set())
            opened.clear()


@pytest.mark.parametrize("fault", ["date", "count", "float_count", "table", "duplicate", "scope", "kind", "dtype"])
def test_physical_partition_must_match_native_index_and_schema(tmp_path, capsys, fault):
    import pyarrow as pa
    import pyarrow.parquet as pq

    pin = acquire(tmp_path, capsys, FIRST, LAST)
    receipt = publish(tmp_path, capsys, pin)
    lake = tmp_path / "PrajnaData" / "market_data"
    meta = json.loads((lake / "daily_versions" / pin[:2] / pin).read_bytes())
    part = next(p for p in meta["partitions"] if p["table"] == "daily")
    if fault == "date":
        part["date"] = "2024-05-06"
    elif fault == "count":
        part["count"] += 1
    elif fault == "float_count":
        part["count"] = float(part["count"])
    elif fault == "table":
        part["table"] = "status"
    elif fault == "duplicate":
        meta["partitions"].append(part)
    else:
        path = lake / "daily_parquet" / part["sha256"][:2] / part["sha256"]
        table = pq.ParquetFile(path).read(use_threads=False)
        if fault == "dtype":
            table = table.set_column(table.schema.get_field_index("volume"), "volume",
                                     table["volume"].cast(pa.float64()))
        else:
            key = b"scope" if fault == "scope" else b"data_kind"
            table = table.replace_schema_metadata({**table.schema.metadata, key: b"different"})
        buffer = pa.BufferOutputStream()
        pq.write_table(table, buffer)
        raw = buffer.getvalue().to_pybytes()
        key = part["sha256"] = sha256(raw).hexdigest()
        path = lake / "daily_parquet" / key[:2] / key
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
    fake, approval, replay = _replace_pin(lake, pin, meta, receipt)
    args = ("init-packs", "--publish-etf", fake, *SCOPE)
    data_report(tmp_path, capsys, *args, "--preview", code=2)
    data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", approval, code=2)
    data_report(tmp_path, capsys, "init-packs", "--etf-handoff-version", replay, *SCOPE, "--offline", code=2)
    for group in ("daily_acquisitions", "daily_acquisition_commits"):
        (lake / group / meta["acquisition"]["request_id"][:2] / meta["acquisition"]["request_id"]).write_text(pin)
    assert data_report(tmp_path, capsys, "init-packs", "--etf-handoff-version", receipt["etf_handoff_version"],
                       *SCOPE, "--offline") == receipt
