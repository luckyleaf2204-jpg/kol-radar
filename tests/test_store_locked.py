"""2026-12-15: one "database is locked" must not freeze a connection (pinned snapshot, WAL growing, writes dead)."""
import sqlite3

import pytest

from insiders.track import Store


def test_a_refused_write_does_not_pin_the_snapshot_or_kill_later_writes(tmp_path):
    a, b = Store(tmp_path / "x.db"), Store(tmp_path / "x.db")
    b.db.execute("PRAGMA busy_timeout=50")
    a.db.execute("INSERT INTO nc_signal (mint, kind, t) VALUES ('a', 'NEW', 1)")        # a holds the write lock
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        b.x("INSERT INTO nc_signal (mint, kind, t) VALUES ('b', 'NEW', 1)")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        b.db.executemany("INSERT INTO nc_signal (mint, kind, t) VALUES (?, 'NEW', 1)", [("b",)])
    assert not b.db.in_transaction
    a.db.commit()
    assert b.q("SELECT COUNT(*) n FROM nc_signal")[0]["n"] == 1
    for i in range(50):
        a.x("INSERT INTO nc_signal (mint, kind, t) VALUES (?, 'NEW', 1)", (f"m{i}",))
    _, log, done = a.db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
    assert log == done                                       # nothing pinned: the whole WAL folds
    assert b.x("INSERT INTO nc_signal (mint, kind, t) VALUES ('b', 'NEW', 1)") == 1


def test_an_open_batch_is_left_to_its_caller(tmp_path):
    s = Store(tmp_path / "y.db")
    s.db.execute("INSERT INTO nc_signal (mint, kind, t) VALUES ('a', 'NEW', 1)")
    with pytest.raises(sqlite3.IntegrityError):
        s.db.execute("INSERT INTO nc_signal (mint, kind, t) VALUES ('a', 'NEW', 1)")
    s.db.commit()
    assert s.q("SELECT COUNT(*) n FROM nc_signal")[0]["n"] == 1
