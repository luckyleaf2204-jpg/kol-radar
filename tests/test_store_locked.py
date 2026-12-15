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


@pytest.mark.parametrize("bad", [2 ** 70, "\ud800"])
def test_a_value_sqlite_cannot_take_does_not_leave_the_transaction_open(tmp_path, bad, capsys):
    a, b = Store(tmp_path / "z.db"), Store(tmp_path / "z.db")
    with pytest.raises((OverflowError, UnicodeEncodeError)):
        b.x("INSERT INTO nc_signal (mint, kind, t) VALUES (?, 'NEW', 1)", (bad,))
    assert not b.db.in_transaction and "[db]" in capsys.readouterr().err
    b.q("SELECT COUNT(*) n FROM nc_signal")
    a.x("INSERT INTO nc_signal (mint, kind, t) VALUES ('a', 'NEW', 1)")
    assert b.x("INSERT INTO nc_signal (mint, kind, t) VALUES ('b', 'NEW', 1)") == 1


def test_a_connection_stuck_on_an_old_snapshot_heals_after_one_refusal(tmp_path):
    a, b = Store(tmp_path / "h.db"), Store(tmp_path / "h.db")
    b.db.execute("BEGIN")
    b.q("SELECT COUNT(*) n FROM nc_signal")                  # an old snapshot, however it came to stay open
    a.x("INSERT INTO nc_signal (mint, kind, t) VALUES ('a', 'NEW', 1)")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        b.x("INSERT INTO nc_signal (mint, kind, t) VALUES ('b', 'NEW', 1)")
    assert b.x("INSERT INTO nc_signal (mint, kind, t) VALUES ('b', 'NEW', 1)") == 1
    assert b.db.execute("ROLLBACK") is None                   # a caller's own ROLLBACK after the healing is harmless
