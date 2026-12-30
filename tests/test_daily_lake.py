"""Daily intake contract. All rows are invented and all roots disposable."""

import hashlib
from datetime import UTC, date, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

pytest.importorskip("duckdb", reason="Install the daily extra to run the DuckLake contract")
from prajna_core.data.daily_lake import DailyLake, Shard  # noqa: E402

MON, TUE, WED = (date(2025, 1, i) for i in (6, 7, 8))
END = datetime(2025, 1, 9, tzinfo=UTC)
CODE = "000001.XSHE"


def sample(root, days=(MON, TUE), prices=(12300, 12400), *, part="a", source="feed", code=CODE):
    path = root / f"{source}-{part}-{prices[0]}.parquet"
    pq.write_table(
        pa.table(
            {
                "symbol": [code] * len(days),
                "session": days,
                "open_e4": prices,
                "high_e4": prices,
                "low_e4": prices,
                "close_e4": prices,
                "volume": [200] * len(days),
                "amount_e4": [200 * p for p in prices],
            }
        ),
        path,
        row_group_size=1,
        compression="NONE",
        write_statistics=False,
    )
    return Shard(
        source,
        part,
        code,
        days,
        path.stat().st_size,
        hashlib.sha256(path.read_bytes()).hexdigest(),
        END,
        END,
        END,
    ), path


def allowed(source, symbol, day, fields):
    return source == "feed" and symbol == CODE and day in (MON, TUE, WED)


def load(lake, days=(MON, TUE), version=None, **kw):
    return lake.read(CODE, days, ("close_e4",), version=version, **{"as_of": END, **kw})


def test_publish_reopen_and_retry(tmp_path):
    root = tmp_path / "new"
    part, path = sample(tmp_path)
    lake = DailyLake.create(root, allowed)
    snapshot = lake.publish(part, path)
    reopened = DailyLake(root, allowed)
    assert reopened.publish(part, path) == snapshot
    result = load(reopened, version=snapshot)
    assert result.column("close_e4").to_pylist() == [12300, 12400]
    assert result.column("session").to_pylist() == [MON, TUE]
    assert result.column("source").to_pylist() == ["feed", "feed"]


@pytest.mark.parametrize("bad", [0, -1, True, "1", 9999])
def test_invalid_snapshot_cannot_read_head(tmp_path, bad):
    lake = DailyLake.create(tmp_path / "root", allowed)
    lake.publish(*sample(tmp_path))
    with pytest.raises(ValueError, match="Invalid snapshot"):
        load(lake, version=bad)


def test_increment_correction_and_overlapping_keys(tmp_path):
    lake = DailyLake.create(tmp_path / "root", allowed)
    a, p = sample(tmp_path)
    v1 = lake.publish(a, p)
    b, q = sample(tmp_path, (WED,), (13000,), part="b")
    v2 = lake.publish(b, q)
    with pytest.raises(ValueError, match="overlap"):
        lake.publish(*sample(tmp_path, (TUE, WED), (12000, 12001), part="c"))
    fix, new = sample(tmp_path, prices=(12401, 12402))
    v3 = lake.publish(fix, new, replaces=a.sha256)
    assert v3 == v2 + 1 == v1 + 2
    assert lake.publish(fix, new, replaces=a.sha256) == v3
    with pytest.raises(ValueError, match="revision"):
        lake.publish(a, p)
    assert load(lake, (MON, TUE, WED))["close_e4"].to_pylist() == [12401, 12402, 13000]
    assert load(lake, version=v1)["close_e4"].to_pylist() == [12300, 12400]
    assert load(lake, (MON, TUE, WED), version=v2)["close_e4"].to_pylist() == [12300, 12400, 13000]
    with pytest.raises(ValueError, match="coverage"):
        load(lake, (WED,), version=v1)


def test_scope_expiry_visibility_and_physical_bounds(tmp_path):
    from datetime import timedelta

    part, p = sample(tmp_path)
    root = tmp_path / "db"
    lake = DailyLake.create(root, allowed)
    version = lake.publish(part, p)
    narrow = DailyLake(
        root, lambda s, x, d, f: allowed(s, x, d, f) and d == MON and f == ("close_e4",)
    )
    assert load(narrow, (MON,))["close_e4"].to_pylist() == [12300]
    with pytest.raises(PermissionError):
        load(narrow)
    with pytest.raises(ValueError):
        load(lake, as_of=END - timedelta(seconds=1))
    with pytest.raises(ValueError):
        load(lake, version=version + 100)
    with pytest.raises(ValueError):
        lake.read(CODE, (MON,), ("symbol",), as_of=END)
    permissions = iter([True, False])
    revoked = DailyLake(root, lambda *_: next(permissions))
    with pytest.raises(PermissionError):
        load(revoked, (MON,))


def test_same_size_replacement_and_missing_object(tmp_path):
    root = tmp_path / "db"
    lake = DailyLake.create(root, allowed)
    a, p = sample(tmp_path)
    version = lake.publish(a, p)
    obj = next(root.rglob(a.sha256 + ".parquet"))
    b, q = sample(tmp_path, prices=(13300, 13400))
    assert a.size == b.size
    q.chmod(0o400)
    q.replace(obj)
    with pytest.raises(ValueError):
        load(lake, version=version)
    obj.unlink()
    with pytest.raises(FileNotFoundError):
        load(lake)


def test_backup_relocation(tmp_path):
    import shutil

    root = tmp_path / "db"
    lake = DailyLake.create(root, allowed)
    part, p = sample(tmp_path)
    old = lake.publish(part, p)
    new = lake.publish(*sample(tmp_path, prices=(12500, 12501)), replaces=part.sha256)
    backup = tmp_path / "backup"
    lake.backup(backup)
    root.rename(tmp_path / "unavailable")
    restored = DailyLake.restore(backup, tmp_path / "restored", allowed)
    shutil.rmtree(backup)
    assert load(restored, version=old)["close_e4"].to_pylist() == [12300, 12400]
    assert load(restored, version=new)["close_e4"].to_pylist() == [12500, 12501]
    assert restored.publish(*sample(tmp_path, (WED,), (12502,), part="b")) == new + 1
    assert load(restored, (WED,))["close_e4"].to_pylist() == [12502]


def _publish_process(root, part, path, old, crash):
    import os

    calls = 0

    def scope(*args):
        nonlocal calls
        calls += 1
        if crash == "before" and calls == len(part.sessions) + 1:
            os._exit(71)
        return allowed(*args)

    DailyLake(root, scope).publish(part, path, replaces=old)
    if crash == "after":
        os._exit(72)


def run_writer(root, part, path, old, crash=None):
    import multiprocessing

    worker = multiprocessing.get_context("spawn").Process(
        target=_publish_process, args=(root, part, path, old, crash)
    )
    worker.start()
    worker.join(20)
    if worker.is_alive():
        worker.terminate()
        worker.join()
        pytest.fail("writer timeout")
    assert worker.exitcode == {None: 0, "before": 71, "after": 72}[crash]


@pytest.mark.parametrize("crash", ["before", "after"])
def test_crash_retry(tmp_path, crash):
    root = tmp_path / "daily"
    lake = DailyLake.create(root, allowed)
    a, p = sample(tmp_path)
    old = lake.publish(a, p)
    b, q = sample(tmp_path, prices=(13500, 13600))
    run_writer(root, b, q, a.sha256, crash)
    reboot = DailyLake(root, allowed)
    expected = [12300, 12400] if crash == "before" else [13500, 13600]
    assert load(reboot)["close_e4"].to_pylist() == expected
    assert reboot.publish(b, q, replaces=a.sha256) == old + 1
    assert load(reboot, version=old)["close_e4"].to_pylist() == [12300, 12400]
    assert load(reboot)["close_e4"].to_pylist() == [13500, 13600]
    reboot.backup(tmp_path / "recovery")


def test_wal_long_reader_during_replacement(tmp_path):
    import duckdb

    root = tmp_path / "db"
    lake = DailyLake.create(root, allowed)
    a, p = sample(tmp_path)
    old = lake.publish(a, p)
    b, q = sample(tmp_path, prices=(14400, 14500))
    # Independent SQL observer of both sides of the actual transaction.
    with duckdb.connect(config={"threads": 1, "autoinstall_known_extensions": False}) as reader:
        reader.execute(f"""load sqlite;load ducklake;
          attach 'ducklake:sqlite:{root}/catalog.sqlite' as dl
          (data_path '{root}/facts/',meta_journal_mode 'WAL');use dl;begin""")
        sql = """select close_e4,sha from daily join coverage using(symbol,session)
               order by session"""
        original = [(12300, a.sha256), (12400, a.sha256)]
        assert reader.execute(sql).fetchall() == original
        run_writer(root, b, q, a.sha256)
        assert reader.execute(sql).fetchall() == original
        reader.execute("commit")
        assert reader.execute(sql).fetchall() == [(14400, b.sha256), (14500, b.sha256)]
    assert load(lake, version=old)["close_e4"].to_pylist() == [12300, 12400]


def test_read_receipt_and_minimal_physical_io(tmp_path, monkeypatch):
    root = tmp_path / "db"
    a, p = sample(tmp_path)
    lake = DailyLake.create(root, allowed)
    version = lake.publish(a, p)
    obj = next(root.rglob(a.sha256 + ".parquet"))
    assert obj.stat().st_nlink == 1 and not p.samefile(obj)
    footer_size = int.from_bytes(p.read_bytes()[-8:-4], "little") + 8
    chunk = pq.read_metadata(p).row_group(1).column(5)
    reads = []
    original = Path.open

    class Observed:
        def __init__(self, f):
            self.file = f

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.file.close()

        def __getattr__(self, key):
            return getattr(self.file, key)

        def read(self, length):
            reads.append((self.file.tell(), length))
            return self.file.read(length)

    def watch(path, *args, **kw):
        f = original(path, *args, **kw)
        return Observed(f) if path == obj else f

    from prajna_core.data import daily_parquet

    disabled = []
    disable = daily_parquet.disable_readahead

    def observed_disable(fd):
        assert not reads
        disable(fd)
        disabled.append(fd)

    monkeypatch.setattr(daily_parquet, "disable_readahead", observed_disable)
    monkeypatch.setattr(Path, "open", watch)
    with pytest.raises(PermissionError):
        load(DailyLake(root, lambda *_: False))
    assert reads == []
    result = load(lake, (TUE,))
    assert len(disabled) == 1
    assert reads == [
        (a.size - footer_size, footer_size),
        (chunk.dictionary_page_offset, chunk.total_compressed_size),
    ]
    assert result.schema.metadata[b"snapshot"] == str(version).encode()


def test_invalid_ingress_never_published(tmp_path):
    from dataclasses import replace

    a, p = sample(tmp_path)
    root = tmp_path / "db"
    lake = DailyLake.create(root, allowed)
    with pytest.raises(ValueError):
        lake.publish(replace(a, sessions=(MON, WED)), p)
    assert not list(root.rglob("*.parquet"))
    with pytest.raises(ValueError):
        lake.publish(replace(a, sha256="0" * 64), p)
    with pytest.raises(ValueError):
        lake.publish(replace(a, sessions=(MON, MON)), p)
    with pytest.raises(PermissionError):
        lake.publish(replace(a, source="not-allowed"), p)
    with pytest.raises(ValueError):
        lake.publish(replace(a, public=END.replace(year=2024), received=END.replace(year=2024)), p)
    with pytest.raises(ValueError):
        load(lake)


def test_actual_column_bytes_and_writable_alias(tmp_path):
    import os

    lake = DailyLake.create(tmp_path / "db", allowed)
    part, p = sample(tmp_path)
    lake.publish(part, p)
    obj = next((tmp_path / "db").rglob(part.sha256 + ".parquet"))
    os.link(obj, tmp_path / "link")
    with pytest.raises(ValueError, match="immutable"):
        load(lake)
    (tmp_path / "link").unlink()
    offset = pq.read_metadata(p).row_group(0).column(5).data_page_offset
    bad = bytearray(p.read_bytes())
    bad[offset] ^= 1
    replacement = tmp_path / "replacement"
    replacement.write_bytes(bad)
    replacement.chmod(0o400)
    replacement.replace(obj)
    with pytest.raises(ValueError, match="content"):
        load(lake, (MON,))


def test_writer_conflict_and_revocation_roll_back(tmp_path):
    a, p = sample(tmp_path)
    b, q = sample(tmp_path, prices=(15500, 15501))
    root = tmp_path / "db"
    lake = DailyLake.create(root, allowed)
    old = lake.publish(a, p)
    attempts = 0

    def revoke(*args):
        nonlocal attempts
        attempts += 1
        if attempts > len(a.sessions):
            with pytest.raises(BlockingIOError):
                lake.publish(b, q, replaces=a.sha256)
            return False
        return allowed(*args)

    with pytest.raises(PermissionError):
        DailyLake(root, revoke).publish(b, q, replaces=a.sha256)
    assert load(lake).schema.metadata[b"snapshot"] == str(old).encode()
    assert load(lake)["close_e4"].to_pylist() == [12300, 12400]
    with pytest.raises(PermissionError):
        DailyLake(root, lambda *_: False).backup(tmp_path / "deny")
    assert not (tmp_path / "deny").exists()


def test_reject_unbounded_groups_and_wrong_units(tmp_path):
    from dataclasses import replace

    lake = DailyLake.create(tmp_path / "db", allowed)
    a, p = sample(tmp_path)
    tab = pq.read_table(p)
    for rows, reason in [(2, "group"), (1, "units")]:
        if rows == 1:
            tab = tab.set_column(7, "amount_e4", pa.array([1, 1]))
        pq.write_table(tab, p, row_group_size=rows, write_statistics=False)
        invalid = replace(
            a, size=p.stat().st_size, sha256=hashlib.sha256(p.read_bytes()).hexdigest()
        )
        with pytest.raises(ValueError, match=reason):
            lake.publish(invalid, p)


def test_footer_cannot_carry_prices_from_another_session(tmp_path):
    from dataclasses import replace

    lake = DailyLake.create(tmp_path / "db", allowed)
    a, p = sample(tmp_path)
    tab = pq.read_table(p)
    pq.write_table(tab, p, row_group_size=1, write_statistics=True)
    assert pq.read_metadata(p).row_group(1).column(5).statistics.min == 12400
    with pytest.raises(ValueError, match="statistics"):
        lake.publish(
            replace(a, size=p.stat().st_size, sha256=hashlib.sha256(p.read_bytes()).hexdigest()), p
        )
