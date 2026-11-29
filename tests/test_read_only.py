import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from prajnatrade.read_only import connect


def test_read_only_distinguishes_writer_wal_and_rollback_journal(tmp_path: Path) -> None:
    path = tmp_path / "ledger.sqlite"
    writer = sqlite3.connect(path)
    writer.execute("CREATE TABLE days (date TEXT)")
    writer.execute("INSERT INTO days VALUES ('2024-01-01')")
    writer.commit()
    before = path.read_bytes()

    writer.execute("BEGIN IMMEDIATE")
    with pytest.raises(ValueError, match="active writer"):
        connect(path)
    writer.execute("INSERT INTO days VALUES ('2024-01-02')")
    active_journal = Path(f"{path}-journal")
    journal_before = active_journal.read_bytes()
    with pytest.raises(ValueError, match="active writer"):
        connect(path)
    assert active_journal.read_bytes() == journal_before
    writer.rollback()
    assert path.read_bytes() == before

    journal = Path(f"{path}-journal")
    journal.write_bytes(b"synthetic recovery journal")
    with pytest.raises(ValueError, match="rollback journal"):
        connect(path)
    assert path.read_bytes() == before
    journal.unlink()

    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("BEGIN IMMEDIATE")
    with pytest.raises(ValueError, match="active writer"):
        connect(path)
    writer.rollback()
    writer.execute("INSERT INTO days VALUES ('2024-01-02')")
    writer.commit()
    before = path.read_bytes()
    wal = Path(f"{path}-wal")
    wal_before = wal.read_bytes()
    with pytest.raises(ValueError, match="non-empty WAL"):
        connect(path)
    assert path.read_bytes() == before
    assert wal.read_bytes() == wal_before
    writer.close()

    with closing(connect(path)) as reader:
        assert [row["date"] for row in reader.execute("SELECT date FROM days ORDER BY date")] == [
            "2024-01-01", "2024-01-02",
        ]
