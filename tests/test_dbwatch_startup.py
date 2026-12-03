import io
import sqlite3

from insiders import dbwatch as D


def test_startup_checkpoint_folds_a_big_wal(tmp_path):
    p = tmp_path / "t.db"
    db = sqlite3.connect(p)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA wal_autocheckpoint=0")
    db.execute("CREATE TABLE t (x BLOB)")
    for _ in range(80):
        db.execute("INSERT INTO t VALUES (?)", (b"x" * (1 << 20),))
        db.commit()
    wal = tmp_path / "t.db-wal"
    assert wal.stat().st_size > (64 << 20)                      # left open, no transaction: like a killed process
    out = io.StringIO()
    r = D.startup_checkpoint(p, out=out)
    assert r is not None and r[0] == 0 and "đã gộp" in out.getvalue()
    assert not wal.exists() or wal.stat().st_size == 0
    assert sqlite3.connect(p).execute("SELECT COUNT(*) FROM t").fetchone()[0] == 80
    db.close()


def test_startup_checkpoint_skips_small_or_missing_wal(tmp_path):
    p = tmp_path / "t.db"
    sqlite3.connect(p).execute("CREATE TABLE t (x)")
    assert D.startup_checkpoint(p) is None
    assert D.startup_checkpoint(tmp_path / "none.db") is None
