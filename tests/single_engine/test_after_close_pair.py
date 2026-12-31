"""A late day settles without inventing an intent or losing the next eligible close."""
import json

import pytest
from test_rebuild_stock_window import control
from test_rebuild_stock_window import sample as sample

from prajna import app
from prajna.engine import books, initial
from prajna.shadow.dashboard import snapshot


def test_first_timely_close_starts_each_benchmark_once():
    opening = initial("3000", lot=100, fee_rate=0)
    prior = {}
    for seq in range(8):
        day = f"2026-01-0{5 + seq//2}"
        phase = "close" if seq % 2 else "open"
        ready = phase == "close" and seq > 1
        prior = books(prior, opening, day, phase, {"A": 10}, {}, None, portfolio=True, stock=False,
                      eligible=ready, ready=ready, seq=seq, total=8, previous_day="2026-01-05", symbols=["A"])
        for role in ("benchmark", "buy_hold"):
            book = prior[role]
            assert book["pending"] == ({"A": "1"} if seq == 3 else None)
            assert bool(book["fills"]) == (seq == 4)
            if seq >= 4:
                assert book["constructed"] == "2026-01-07"


@pytest.mark.isolation
@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_rolling_pair_only_shows_committed_prefix_and_resumes_after_open(tmp_path, sample, monkeypatch):
    owner = tmp_path.parent / (tmp_path.name + "-owner")
    owner.mkdir(mode=0o700)
    monkeypatch.setenv("PRAJNA_DATA_DIR", str(owner))
    ledger = tmp_path.parent / (tmp_path.name + "-ledger")
    account = dict(lot=100, cash="2000", min_commission="0", sell_tax_rate="0", fee_rate="0")
    study = dict(account=account, period=1, pricing="raw", strategy="momentum", mode="validation")
    path = control(tmp_path, study=study, data_kind="synthetic")
    validate = dict(mode="validation", workspace=tmp_path)
    assert app.execute(ledger, "three", **validate)["complete"]
    assert app.execute(ledger, "three", show=True, **validate)["final_nav"]

    names = ("track", "reference")
    first, last = sample["development"]
    spec = dict(study, mode="shadow", validation_name="three", shadow_calendar=[first, last])

    def publish(name, day):
        part = name if day == first else name + "-" + day.replace("-", "")
        raw = dict(json.loads(path.read_text()), name=part, development=[day],
                   warmup=sample["warmup"] if day == first else [first],
                   study=spec if name == names[0] else dict(spec, reference_of=names[0]))
        target = path.with_name(part + ".json")
        target.write_text(json.dumps(raw))
        target.chmod(0o600)
        return target

    for name in names:
        publish(name, first)
    options = dict(workspace=tmp_path)
    with pytest.raises(PermissionError):
        app.execute(ledger, names[1], start_shadow=True, mode="shadow", **options)
    started = app.start_shadow_pair(ledger, names, **options)
    assert all(started[k]["phases"] == 0 for k in names)

    for action in (dict(show=True), dict(advance=(first, "open"))):
        with pytest.raises(PermissionError):
            app.execute(ledger, names[1], mode="shadow", **options, **action)

    def settle(day):
        return app.after_close(ledger, names, day, paired=True, **options)

    def board():
        return snapshot(ledger, names, paired=True, **options)["rows"][0]

    settled = settle(last)
    assert settled["track"]["rows"][-1]["state"]["no_decision"]
    assert settled["reference"]["rows"][-1]["target"] == {sample["symbols"][0]: "1"}
    prefix = board()["curve"]
    assert [r["date"] for r in prefix] == [first]
    publish("track", last)
    with pytest.raises((FileNotFoundError, PermissionError)):
        settle(last)
    second = publish("reference", last)
    original = second.read_text()
    second.write_text(json.dumps(dict(json.loads(original), snapshot=999)))
    with pytest.raises(ValueError, match="Mismatched Shadow windows"):
        settle(last)
    assert app.execute(ledger, names[0], mode="shadow", show=True, **options)["phases"] == 2
    second.write_text(original)
    execute = app.execute

    def interrupt(root, name, **kwargs):
        if name == "reference" and kwargs.get("advance") == (last, "close"):
            raise RuntimeError("interrupted before comparison close")
        return execute(root, name, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(app, "execute", interrupt)
        with pytest.raises(RuntimeError, match="interrupted before comparison close"):
            settle(last)
    assert board()["curve"] == prefix and board()["waiting"]

    def resume(root, name, **kwargs):
        assert kwargs.get("advance") != (last, "open"), "opening was replayed"
        return execute(root, name, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(app, "execute", resume)
        result = settle(last)
        assert settle(last) == result
    assert [result[n]["phases"] for n in names] == [4, 4]
    assert board()["curve"][:-1] == prefix and not board()["waiting"]
    assert board()["curve"][-1]["tracking"] < board()["curve"][-1]["backtest"]
    second.write_text(json.dumps(dict(json.loads(second.read_text()), snapshot=999)))
    with pytest.raises((ValueError, PermissionError)):
        board()
