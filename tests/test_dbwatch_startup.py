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


def test_prune_drops_dead_half_copies_but_not_other_folders(tmp_path):
    import os
    import time
    from insiders import backup as B
    for name in ("20261203T010000Z", "20261203T020000Z", "20261203T030000Z"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "manifest.json").write_text("{}")
    dead, fresh, other = tmp_path / "20261203T011500Z", tmp_path / "20261203T040000Z", tmp_path / "keepme"
    for d in (dead, fresh, other):
        d.mkdir()
    old = time.time() - 7200
    os.utime(dead, (old, old))
    os.utime(other, (old, old))
    gone = {d.name for d in B.prune(tmp_path, keep=2)}
    assert gone == {"20261203T010000Z", "20261203T011500Z"}
    assert fresh.exists() and other.exists()
