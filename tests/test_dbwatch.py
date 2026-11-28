import io
import sqlite3

from insiders import dbwatch


def _db(tmp_path):
    p = tmp_path / "t.db"
    c = sqlite3.connect(p)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE a (x)")
    c.commit()
    return p, c


def test_small_wal_does_nothing(tmp_path):
    p, c = _db(tmp_path)
    exits = []
    g = dbwatch.WalGuard(p, exit_fn=exits.append, out=io.StringIO())
    assert g.check() is None and exits == [] and g.stat["checkpoint"] is not None
    c.close()


def test_big_wal_dumps_stacks_once_per_period(tmp_path, monkeypatch):
    p, c = _db(tmp_path)
    c.execute("INSERT INTO a VALUES (1)")
    c.commit()
    monkeypatch.setattr(dbwatch, "DUMP_BYTES", 1)
    monkeypatch.setattr(dbwatch, "MIN_FREE_BYTES", 0)
    r = c.execute("SELECT * FROM a")                     # an open reader: the WAL stays
    r.fetchone()
    out, t = io.StringIO(), [1000.0]
    g = dbwatch.WalGuard(p, exit_fn=lambda n: None, now=lambda: t[0], out=out)
    assert g.check() == "dump" and "walguard" in out.getvalue()
    assert g.check() is None                              # not again within DUMP_EVERY_S
    t[0] += dbwatch.DUMP_EVERY_S
    assert g.check() == "dump" and g.stat["dumps"] == 2
    c.close()


def test_huge_wal_or_full_disk_exits(tmp_path, monkeypatch):
    p, c = _db(tmp_path)
    c.execute("INSERT INTO a VALUES (1)")
    c.commit()
    r = c.execute("SELECT * FROM a")
    r.fetchone()
    monkeypatch.setattr(dbwatch, "EXIT_BYTES", 1)
    exits = []
    g = dbwatch.WalGuard(p, exit_fn=exits.append, out=io.StringIO())
    assert g.check() == "exit" and exits == [3]
    monkeypatch.setattr(dbwatch, "EXIT_BYTES", 1 << 40)
    monkeypatch.setattr(dbwatch, "MIN_FREE_BYTES", 1 << 60)  # "the disk is full"
    assert g.check() == "exit" and exits == [3, 3]
    c.close()


def test_off_by_env(monkeypatch, tmp_path):
    monkeypatch.setenv("INSIDER_WAL_GUARD", "0")
    assert dbwatch.start(tmp_path / "x.db") is None
