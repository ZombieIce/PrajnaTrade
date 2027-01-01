import json
from datetime import date, datetime

import pytest
from test_single_stock_year import annual_sample
from test_single_tdx_daily import AT, A, B, build_tdx_zip, packet

from prajna import stock_window
from prajna.data.daily_lake import TDX, file_digest
from prajna.data.stock_month import refresh_year
from prajna.data.stock_terms import publish as publish_terms
from prajna.data.stock_year import select_stock
from prajna.data.tdx_daily import publish_day


def test_named_market_daily_suffix(tmp_path, monkeypatch):
    args = annual_sample(tmp_path, more=True)
    lake = args[0]
    allow = lake.scope
    refresh_year(*args, permit=allow)
    warmup = [date(2025, 1, d) for d in (2, 3)]
    select_stock(lake, 2025, {B: tuple(warmup)}, permit=allow)
    day = date(2025, 1, 6)
    path = tmp_path / "packet.zip"
    path.write_bytes(build_tdx_zip(str(day), packet()))
    sha = file_digest(path)
    version = publish_day(lake, path, day, sha, AT, AT, stocks=[A, B], exact=[B],
                          previous_session=warmup[-1], permit=allow, evidence="c" * 64)
    dates = warmup + [day]
    with lake.writer():
        terms = publish_terms(lake, [B], dates, {B: "b"*64}, [], allow,
                              limits={(B, d): (9, 11) for d in dates}, evidence="e"*64)
    version = terms["snapshot"]
    lake.root.rename(tmp_path / "PrajnaData")

    def issue(name, prior=warmup, permit=allow, reuse=False, period=1):
        return stock_window.publish(tmp_path, name, symbols=[B], warmup=list(map(str, prior)),
                                    development=[str(day)], snapshot=version, approved=AT,
                                    permit=permit, data_kind="synthetic", study={"period": period}, reuse=reuse,
                                    stock_terms=terms["id"], evidence="e"*64)

    with pytest.raises(ValueError, match="previous"):
        issue("gap", warmup[:1])
    with pytest.raises(PermissionError):
        issue("bad", permit=lambda source, *_: source != TDX)
    bound = issue("mixed")
    assert bound["sources"][str(day)]["origin"] == sha
    assert bound["study"] == {"period": 1}
    bands, facts = stock_window.read_terms(tmp_path, bound, [B], [str(day)], as_of=AT, check=allow)
    assert not facts and bands[B, str(day)]["evidence"] == "e"*64
    with pytest.raises(PermissionError):
        stock_window.read_terms(tmp_path, bound, [B], [str(day)], check=allow, forward=True,
                                as_of=datetime.fromisoformat(str(day)+"T09:30:00+08:00"))
    with pytest.raises(PermissionError):
        stock_window.read_terms(tmp_path, bound, [B], [str(day)], as_of=AT, check=lambda: False)
    paths = []
    table = stock_window.read_window(tmp_path, bound, before_read=paths.append)
    assert table["source"].to_pylist() == ["quark-stock-1d"] * 2 + [TDX]
    assert table["session"].to_pylist() == [*warmup, day]
    assert [datetime.fromisoformat(t) for t in table["available_at"].to_pylist()] == [args[-1]]*2 + [AT]
    assert all(p.stem in bound["objects"] for p in paths)
    assert len(stock_window.read_window(tmp_path, bound, days=[str(day)], before_read=paths.append)) == 1
    from rebuild_fixture import STOCK_ACCOUNT

    from prajna import app

    owner = tmp_path.parent / (tmp_path.name + "-owner")
    owner.mkdir(mode=0o700)
    monkeypatch.setenv("PRAJNA_DATA_DIR", str(owner))
    output = tmp_path.parent / (tmp_path.name + "-account")
    admission = dict(symbols=[B], warmup=list(map(str, warmup)), development=[str(day)],
                     snapshot=version, approved=AT, permit=allow, data_kind="synthetic",
                     study=dict(period=2, account=STOCK_ACCOUNT, pricing="standard", time_basis="historical_replay"),
                     stock_terms=terms["id"], evidence="e"*64)
    report = app.first_use(output, "new", workspace=tmp_path, admission=admission)
    assert report["complete"] and report["pricing"] == "standard"
    assert app.execute(output, "new", workspace=tmp_path, show=True) == report
    assert app.execute(output, "new", workspace=tmp_path, audit=True)["verified_sessions"] == 3
    assert app.execute(output, "new", workspace=tmp_path, period=1)["complete"]
    band, = (tmp_path / "PrajnaData").glob("**/stock_terms_objects/*.parquet")
    saved = band.rename(tmp_path / "missing.parquet")
    with pytest.raises((OSError, ValueError)):
        app.execute(output, "new", workspace=tmp_path, audit=True)
    saved.rename(band)
    assert app.first_use(output, "new", workspace=tmp_path, admission=admission) == report
    with pytest.raises(FileExistsError):
        issue("mixed")
    assert issue("mixed", reuse=True).identity == bound.identity
    with pytest.raises(FileExistsError):
        issue("mixed", reuse=True, period=2)
    with pytest.raises(PermissionError):
        issue("mixed", reuse=True, permit=lambda *_: False)
    bound.check()
    with pytest.raises(PermissionError):
        stock_window.read_window(tmp_path, bound, before_read=lambda _: bound.path.touch())
    bound.path.write_text(json.dumps(dict(bound, active=False)))
    with pytest.raises(PermissionError):
        issue("mixed", reuse=True)
    assert json.loads(bound.path.read_bytes())["active"] is False


def test_tencent_requires_independent_visible_status(tmp_path, monkeypatch):
    from dataclasses import replace
    from decimal import Decimal
    from unittest.mock import patch

    import duckdb
    from test_rebuild_etf_window import shard_for

    from prajna import etf_window
    from prajna.data.daily_lake import DailyLake, PriceLake
    from prajna.data.market_daily import ingest_etf

    dates = (date(2025, 1, 2), date(2025, 1, 3))
    days = list(map(str, dates))
    stamp = datetime.fromisoformat("2025-01-16T08:00:00+08:00")
    path = tmp_path / "etf.json"
    rows = [[d, "1.00", "1.02", "1.03", "0.99", "123.00"] for d in days]
    path.write_text(json.dumps({"code": 0, "data": {"sh510300": {"day": rows}}}))
    lake = DailyLake.create(tmp_path / "PrajnaData", lambda *_: True)
    snapshot = ingest_etf(lake, path, file_digest(path), "510300.XSHG", dates, part="sample",
                          received=stamp, approved=stamp, permit=lake.scope)

    def issue(name, permit=lake.scope, reuse=False):
        return etf_window.publish(tmp_path, name, symbols=["510300"], warmup=days[:1],
                                  development=days[1:], snapshot=snapshot, approved=stamp,
                                  permit=permit, data_kind="synthetic", study={"period": 1}, reuse=reuse)

    with pytest.raises(ValueError, match="status"):
        issue("missing")
    old, original_path = shard_for(tmp_path, days, "510300", False)
    snapshot = PriceLake(lake.root, lake.scope).publish(old, original_path)
    with pytest.raises(PermissionError):
        issue("denied", lambda source, *_: source == "tencent-etf-1d")
    reads = []
    original = etf_window.read_groups

    def record(*args):
        reads.append(args[-1])
        return original(*args)

    monkeypatch.setattr(etf_window, "read_groups", record)
    bound = issue("qq")
    assert issue("qq", reuse=True).identity == bound.identity
    with pytest.raises(PermissionError):
        issue("qq", permit=lambda *_: False, reuse=True)
    bound.check()
    assert bound["study"] == {"period": 1}
    reads.clear()
    with patch.object(duckdb, "connect", wraps=duckdb.connect) as opened:
        result = etf_window.read_window(tmp_path, bound, days=days[1:], before_read=lambda _: True)
    assert opened.call_count == 1
    assert reads == [("suspended", "suspended_source", "suspended_visible"), ("open_e4", "close_e4")]
    fields = {r["field"]: r for r in result["observations"]}
    assert fields["etf_close"]["value"] == Decimal("1.02")
    assert datetime.fromisoformat(fields["etf_close"]["available_at"]) == stamp
    assert fields["suspended"]["value"] is False
    assert all(not set(cols) & {"etf_open", "etf_close", "volume", "amount_e4"} for cols in reads)
    assert ("open_e4", "close_e4") in reads
    with pytest.raises(PermissionError):
        etf_window.load_window(tmp_path, "qq", mode="validation")
    from prajna.data.market_daily import ingest_status

    with pytest.raises(PermissionError):
        etf_window.publish(tmp_path, "l3", symbols=["510300"], warmup=days[:1],
                           development=days[1:], snapshot=snapshot, approved=stamp,
                           permit=lake.scope, data_kind="synthetic", study={"mode": "shadow"})
    live = tmp_path / "forward"
    live.mkdir()
    target = DailyLake.create(live / "PrajnaData", lake.scope)
    ingest_etf(target, path, file_digest(path), "510300.XSHG", dates, part="sample",
               received=stamp, approved=stamp, permit=target.scope)
    version = ingest_status(PriceLake(target.root, lake.scope), "510300", dates, [False, False],
                            received=stamp, approved=stamp, evidence="e"*64, permit=lake.scope)
    def admit(mode):
        return etf_window.publish(live, "forward", symbols=["510300"], warmup=days[:1],
                                 development=days[1:], snapshot=version, approved=stamp,
                                 permit=lake.scope, data_kind="synthetic", study={"mode": mode})
    with pytest.raises(PermissionError, match="dual"):
        admit("shadow")
    forward = admit("validation")
    with pytest.raises(PermissionError):
        etf_window.load_window(live, "forward")
    reads.clear()
    projection = etf_window.read_window(live, forward, days=days[1:], opening=True, before_read=lambda _: True)
    assert {row["field"] for row in projection["observations"]} == {"suspended", "etf_open"}
    assert ("open_e4",) in reads and not any("close_e4" in cols for cols in reads)
    assert not projection["shadow_eligible"] and projection["formal_validation_eligible"]
    forward.mode = "shadow"
    with pytest.raises(PermissionError):
        etf_window.read_window(live, forward, before_read=lambda _: True)
    replacement, incoming = shard_for(tmp_path, days, "510300", True)
    snapshot = PriceLake(lake.root, lake.scope).publish(
        replace(replacement, origin=replacement.sha256), incoming, replaces=old.origin)
    with pytest.raises(ValueError, match="conflicting ETF status"):
        issue("halted")
    assert not (bound.path.parent / "halted.json").exists()
