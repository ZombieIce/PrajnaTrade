"""Independent named stock Discovery exercises the existing stock account."""

import json
from datetime import date, timedelta

from test_stock_year import annual_sample

from prajna_core.discovery import main
from prajna_core.market.stock_discovery import bind_stocks
from prajna_core.workspace.roots import resolve_workspace


def test_named_stock_history(tmp_path, capsys):
    from prajna_core.data.stock_month import refresh_year

    roots = resolve_workspace(tmp_path)
    args = annual_sample(tmp_path, more=True)
    lake = args[0]
    roots.state_path.parent.mkdir(mode=0o700)
    roots.strategies.mkdir(mode=0o700)
    refresh_year(*args, permit=lambda *_: True)
    lake.root.rename(roots.data)
    symbol = "000001.XSHE"
    days = [date(2025, 1, 2) + timedelta(days=i) for i in range(2)]
    terms = {(symbol, d): (9, 11) for d in days}
    control = bind_stocks(
        roots,
        "test",
        [symbol],
        days[:1],
        days[1:],
        terms,
        "a" * 64,
        permit=lambda *_: True,
        check=lambda: True,
    )

    def cli(*items, ok=True):
        cmd = ["stock", "--workspace", str(tmp_path), items[0], "--dataset", "test", *items[1:]]
        rc = main(cmd)
        result = capsys.readouterr()
        assert rc == (0 if ok else 2), result.err
        return json.loads(result.out) if ok else None

    strategy = ["--strategy", "momentum", "--parameters", '{"lookback":1}']
    cli("run", "--run", "other", *strategy, "--symbols", "600000.XSHG", ok=False)
    original = cli("run", "--run", "alpha", *strategy)
    restored = cli("resume", "--run", "alpha", "--verify-inputs")
    assert restored == original and original["scope"] == "development"
    preview = cli("preview", *strategy)
    cli("run", "--run", "beta", *strategy, "--preview-id", preview["preview_id"])
    assert len(cli("compare", "--run", "alpha", "beta")["runs"]) == 2
    cli("run", "--run", "beta", *strategy, ok=False)
    payload = json.loads(control.read_bytes())
    payload["expires"] = "2099-01-01T00:00:00+00:00"
    control.write_text(json.dumps(payload))
    assert cli("resume", "--run", "alpha") == original
    payload["active"] = False
    control.write_text(json.dumps(payload))
    cli("resume", "--run", "alpha", ok=False)


def test_bounded_partial_and_revoke(tmp_path):
    import pytest

    from prajna_core.data.daily_parquet import FIELDS
    from prajna_core.data.stock_year import archive_year, select_stock

    a = annual_sample(tmp_path, more=True)
    lake, _, year, _, _, now = a

    def allow(*_):
        return True

    archive_year(*a, permit=allow)
    symbol = "000001.XSHE"
    d = date(2025, 1, 2)
    following = d + timedelta(days=1)
    select_stock(lake, year, {symbol: (d,)}, permit=allow, bounded=True)
    plan = {symbol: (d, following)}
    assert lake.inspect(plan, FIELDS, as_of=now).missing == {symbol: (following,)}

    def revoked(*_):
        return False

    with pytest.raises(PermissionError):
        select_stock(lake, year, {symbol: (following,)}, permit=revoked, bounded=True)
    select_stock(lake, year, {symbol: (following,)}, permit=allow, bounded=True)
    assert lake.read_pool(plan, FIELDS, as_of=now)["volume"].to_pylist() == [200, 500]
