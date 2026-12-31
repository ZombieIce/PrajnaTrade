import json
from datetime import date, timedelta

import pytest
from test_single_stock_year import annual_sample
from test_single_tdx_daily import AT, A, B, build_tdx_zip, packet

from prajna import stock_window
from prajna.data.daily_lake import file_digest
from prajna.data.maintenance import maintain, prepare


def control(root, plan):
    path = root / ".prajna" / "intake" / (plan["name"] + ".json")
    path.touch(mode=0o600)
    path.write_text(json.dumps(plan))
    return path


def test_repair_missing_daily_packet_and_resume(tmp_path):
    folder = tmp_path / ".prajna"
    folder.mkdir(mode=0o700)
    inbox = folder / "intake"
    inbox.mkdir(mode=0o700)
    year = inbox / "year"
    year.mkdir()
    _, _, _, sha, _, stamp = annual_sample(year, more=True)
    daily = inbox / "packet.zip"
    day = "2025-01-06"
    daily.write_bytes(build_tdx_zip(day, packet()))
    plan = dict(name="repair", active=True, etf=False, universe=[A, B],
                admission=dict(data_kind="synthetic", approved=AT.isoformat(), symbols=[B],
                               warmup=["2025-01-02", "2025-01-03"], development=[day]),
                deliveries=[dict(kind="quark", path="year", year=2025, sha256=sha,
                                 received=stamp.isoformat(), approved=stamp.isoformat()),
                            dict(kind="tdx", path="packet.zip", sha256=file_digest(daily),
                                 day=day, previous_session="2025-01-03", evidence="e"*64,
                                 received=AT.isoformat(), approved=AT.isoformat(), stocks=[A, B])])
    plan.update(archive="verified", months=[plan["admission"]["warmup"]])
    path = control(tmp_path, plan)
    with pytest.raises(PermissionError):
        prepare(tmp_path, "repair", mode="shadow")
    assert not (tmp_path / "PrajnaData").exists()
    daily.rename(inbox / "waiting")
    with pytest.raises(FileNotFoundError):
        prepare(tmp_path, "repair")
    year.rename(inbox / "consumed")
    (inbox / "waiting").rename(daily)
    w = prepare(tmp_path, "repair")
    daily.unlink()
    copy = prepare(tmp_path, "repair")
    assert w.identity == copy.identity
    data = stock_window.read_window(tmp_path, copy, before_read=lambda _: True)
    assert data["session"].to_pylist()[-1] == date.fromisoformat(day)
    assert maintain(tmp_path, "repair", action="month") == w["snapshot"]
    maintain(tmp_path, "repair", action="backup")
    with pytest.raises(FileExistsError):
        maintain(tmp_path, "repair", action="restore")
    (tmp_path / "PrajnaData").rename(tmp_path / "retired")
    assert maintain(tmp_path, "repair", action="restore") == w["snapshot"]
    assert maintain(tmp_path, "repair", action="update") == w["snapshot"]
    again = stock_window.read_window(tmp_path, prepare(tmp_path, "repair"), before_read=lambda _: True)
    assert again.equals(data)
    daily.write_bytes(build_tdx_zip(day, packet(price=11)))
    revised = (AT + timedelta(minutes=2)).isoformat()
    old = plan["deliveries"][1]
    new = dict(old, sha256=file_digest(daily), replaces=old["sha256"], received=revised, approved=revised)
    update = dict(plan, name="revision", deliveries=[new], admission=dict(plan["admission"], approved=revised))
    control(tmp_path, update)
    changed = prepare(tmp_path, "revision")
    assert changed["snapshot"] > w["snapshot"]
    daily.unlink()
    assert maintain(tmp_path, "revision", action="update") == changed["snapshot"]
    for frozen, close in ((w, 100000), (changed, 110000)):
        assert stock_window.read_window(tmp_path, frozen, days=[day],
                                        before_read=lambda _: True)["close_e4"][0].as_py() == close
    expired = dict(plan, name="expired", admission=dict(plan["admission"], expires=AT.isoformat()))
    control(tmp_path, expired)
    with pytest.raises(ValueError):
        prepare(tmp_path, "expired")
    path.write_text(json.dumps(dict(plan, active=False)))
    with pytest.raises(PermissionError):
        w.check()
    with pytest.raises(PermissionError):
        prepare(tmp_path, "repair")


def test_forward_status_halt_and_prior_terms(tmp_path):
    from datetime import UTC, datetime

    from prajna import etf_window
    from prajna.data import stock_terms
    from prajna.data.daily_lake import DailyLake

    days = ["2025-01-02", "2025-01-03"]
    dates = tuple(map(date.fromisoformat, days))
    owner = tmp_path / ".prajna"
    owner.mkdir(mode=0o700)
    inbox = owner / "intake"
    inbox.mkdir(mode=0o700)
    lake = DailyLake.create(tmp_path / "PrajnaData", lambda *_: True)
    with lake.writer():
        proof = stock_terms.publish(lake, ["510300"], dates, None, [], lake.scope,
                                    limits={("510300", d): (9, 11) for d in dates}, evidence="e"*64,
                                    authority=dict(mode="shadow", name="cash", reference="paired", evidence="a"*64,
                                                   approved=AT.isoformat()))
    as_of = datetime.now(UTC)
    path = inbox / "qq.json"
    path.write_text(json.dumps({"code": 0, "data": {"sh510300": {"day": [
        [days[0], "10", "10", "10", "10", "1"]]}}}))
    clock = dict(received=AT.isoformat(), approved=AT.isoformat())
    plan = dict(name="cash", active=True, etf=True, admission=dict(study=dict(mode="shadow"),
                symbols=["510300"], warmup=days[:1], development=days[1:], data_kind="synthetic",
                approved=datetime.now(UTC).isoformat(), stock_terms=proof["id"], evidence="e"*64),
                deliveries=[dict(kind="tencent", path=path.name, symbol="510300", days=days[:1],
                                 sha256=file_digest(path), **clock),
                            dict(kind="status", symbol="510300", days=days, suspended=[False, True],
                                 evidence="c"*64, **clock)])
    control(tmp_path, plan)
    w = prepare(tmp_path, "cash", etf=True, mode="shadow")
    result = etf_window.read_window(tmp_path, w, before_read=lambda _: True)
    assert [(r["field"], r["value"]) for r in result["observations"] if r["session"] == days[1]] == [
        ("suspended", True)]
    bands, _ = etf_window.read_terms(tmp_path, w, ["510300"], days, as_of=as_of, check=lake.scope,
                                     forward=True, notices=False)
    assert bands["510300", days[1]]["upper"] == 11
    for label in ("paired", "unexpected"):
        copy = dict(plan, name=label, admission=dict(plan["admission"], study=dict(mode="shadow", reference_of="cash")))
        control(tmp_path, copy)
        other = prepare(tmp_path, label, etf=True, mode="shadow")
        def terms():
            return etf_window.read_terms(tmp_path, other, ["510300"], days, as_of=as_of, check=lake.scope,
                                         forward=True, notices=False)
        if label == "paired":
            assert terms()[0] == bands
        else:
            with pytest.raises(PermissionError):
                terms()
    with pytest.raises(PermissionError):
        etf_window.read_terms(tmp_path, w, ["510300"], days, as_of=AT, check=lake.scope,
                              forward=True, notices=False)


def test_independent_annual_release_before_complete_window(tmp_path):
    from test_single_stock_year import revise_delivery

    owner = tmp_path / ".prajna"
    owner.mkdir(mode=0o700)
    inbox = owner / "intake"
    inbox.mkdir(mode=0o700)
    year = inbox / "year"
    year.mkdir()
    args = revise_delivery(annual_sample(year, partial=True), release="r1")
    days = ["2025-01-02", "2025-01-03"]
    stamp = args[4].isoformat()
    source = dict(kind="quark", path="year", year=2025, sha256=args[3],
                  received=stamp, approved=stamp, through=days[0])
    plan = dict(name="partial", active=True, etf=False, universe=[A, B],
                admission=dict(data_kind="synthetic", approved=AT.isoformat(), symbols=[B],
                               warmup=days[:1], development=days[1:]), deliveries=[source])
    control(tmp_path, plan)
    version = maintain(tmp_path, "partial", action="update")
    with pytest.raises(ValueError, match="Incomplete"):
        prepare(tmp_path, "partial")
    updated = revise_delivery(args, release="r2", close=10.5, add=True, cutoff=days[1])
    later = (updated[4] + timedelta(minutes=1)).isoformat()
    amended = dict(source, sha256=updated[3], replaces=args[3], approved=later, received=later,
                   through=days[1])
    control(tmp_path, dict(plan, name="full", deliveries=[amended]))
    w = prepare(tmp_path, "full")
    assert w["snapshot"] > version
    assert stock_window.read_window(tmp_path, w, before_read=lambda _: True)["close_e4"].to_pylist() == [
        105000, 100000]


def test_shadow_dual_daily_conflict_gap_and_replay(tmp_path):
    from datetime import datetime

    from prajna import etf_window

    days = ["2025-01-02", "2025-01-03"]
    owner = tmp_path / ".prajna"
    owner.mkdir(mode=0o700)
    inbox = owner / "intake"
    inbox.mkdir(mode=0o700)
    clock = dict(received=AT.isoformat(), approved=AT.isoformat(), symbol="510300")
    current = dict(kind="status", days=days, suspended=[False, False], evidence="a"*64, **clock)
    deliveries = [current]
    for day in days:
        path = inbox / day
        path.write_text(json.dumps({"code": 0, "data": {"sh510300": {"day": [
            [day, "10", "10.5", "11", "9", "12"]]}}}))
        deliveries.append(dict(kind="tencent", path=day, sha256=file_digest(path), days=[day], **clock))
    ths = inbox / "ths.json"
    cutoff = (AT + timedelta(minutes=1)).isoformat()
    plan = dict(name="afterclose", active=True, etf=True, admission=dict(study=dict(mode="shadow"),
                symbols=["510300"], warmup=days[:1], development=days[1:], data_kind="synthetic",
                approved=cutoff), deliveries=deliveries)

    def open_day():
        return prepare(tmp_path, "afterclose", etf=True, mode="shadow")

    control(tmp_path, plan)
    with pytest.raises(ValueError, match="dual"):
        open_day()
    confirm = dict(kind="ths", path=ths.name, days=days[1:], sha256="f"*64,
                   time_period="day_1", adjust_type="actual", **clock)
    confirm["approved"] = cutoff
    deliveries.append(confirm)
    control(tmp_path, plan)
    with pytest.raises(FileNotFoundError) as missing:
        open_day()
    assert missing.value.filename == str(ths)
    ms = int(datetime.fromisoformat(days[1]+"T15:00:00+08:00").timestamp()*1000)
    for period, stamp, close, volume in (("minute_1", ms, 10.5, 1200), ("day_1", ms-86400000, 10.5, 1200),
                                         ("day_1", ms, 10.4, 1200), ("day_1", ms, 10.5, 1201),
                                         ("day_1", ms, 10.5, 1200)):
        quote = dict(market="20", code="510300", data_fields=["1", "7", "8", "9", "11", "13", "19"],
                     value=[[stamp, 10, 11, 9, close, volume, None]])
        ths.write_text(json.dumps({"status_code": 0, "data": {"quote_data": [quote]}}))
        confirm.update(time_period=period, sha256=file_digest(ths))
        control(tmp_path, plan)
        if (period, stamp, close, volume) != ("day_1", ms, 10.5, 1200):
            with pytest.raises(ValueError):
                open_day()
    w = open_day()
    assert w["dual"] and any(r[0] == "tencent-ths-etf-1d" for r in w["receipts"].values())
    projection = etf_window.read_window(tmp_path, w, days=days[1:], before_read=lambda _: True)
    close = next(row for row in projection["observations"] if row["field"] == "etf_close")
    assert close["value"] == 10.5 and datetime.fromisoformat(close["available_at"]) == datetime.fromisoformat(cutoff)
    ths.unlink()
    for day in days:
        (inbox / day).unlink()
    assert maintain(tmp_path, "afterclose", action="update", mode="shadow", etf=True) == w["snapshot"]
